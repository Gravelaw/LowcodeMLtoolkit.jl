// What the values of a column mean, and names for codes: "Phase III" where the table holds 3. Charts and tables say the name, every calculation keeps the code.
import { bars } from "./charts.js";
import { button, checkbox, closer, dialog, field, fold, form, h, input, list, namesRows, notice, num, picks, plural, select, table, tick, toast, upload, isType } from "./core.js";
import { openClean } from "./pages-quality.js";
import { metricName } from "./scores.js";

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
  for (const [c, { meaning, order, steps, expected, ...rest }] of Object.entries(prep.columns)) {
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

/** For the Model page: which listed categories have no rows to learn from, or very few, with the offer to join two of them. */
export function categoriesAhead(app, name, columns) {
  const holder = h("div", { role: "status", hidden: true });
  if (!Object.values(app.view.codes?.[name] ?? {}).length) return holder;
  app.act("categories_ahead", { table: name }).then((found) => {
    const mine = found.filter((one) => one.target || (one.said && columns.includes(one.column)));
    if (!mine.length) return;
    const rule = (one) => (one.without.length && !one.target ? ` They follow a rule: ${quoted(one.without.map((c) => c.name))}.` : one.without.length ? ` ${quoted(one.without.map((c) => c.name))}.` : "");
    const join = (one) => one.few.filter((c) => c.near).slice(0, 3).map((c) => button(`Join ${c.name} (${plural(c.rows, "row")}) with ${c.near_name}…`, () => openClean(app, name, [one.column], "replace", { op: "replace", column: one.column, values: { [c.code]: c.near } }), "text"));
    holder.hidden = false;
    holder.replaceChildren(...mine.map((one) => notice(one.target ? "warn" : "beside", `${one.words}${rule(one)}`, h("div", { class: "row" }, button(`What ${one.column} means`, () => openNames(app, name, one.column), "text"), join(one)))));
  }).catch(() => {}); // only a hint: the run says the same
  return holder;
}

/** For a run: how it answers the categories that no training row had, and the trial with steps that are known. */
export function triedSteps(app, run) {
  const kept = run.expected?.columns;
  if (!kept?.length) return null;
  const columns = [...new Set(kept.map((one) => one.column))], steps = columns.filter((c) => run.spec.prep?.columns?.[c]?.order), result = h("div", { role: "status" });
  const look = async (column) => {
    const r = await app.run("try_known_step", { run_id: run.id, column }, `Known steps of ${column}, run ${run.id}`, { always: true });
    if (!r) return;
    const lines = [{ key: "name", label: "Step left out", head: true }, { key: "rows", label: "Rows", num: true }, ...[["rule", "By the rule"], ["average", "By the average effect"], ["known", "When it was learned"]].map(([key, label]) => ({ key, label, num: true, render: (s) => num(s[key], 3) }))];
    const title = `Steps of ${column} left out`, says = `${metricName(r.metric)}, lower is better. Each step was left out, the model trained again without it and asked about its rows. Validation rows only.${r.left_out ? ` ${plural(r.left_out, "step")} left out of the trial, such as those with fewer than ${r.fewest} rows.` : ""}`;
    result.replaceChildren(h("p", { class: "lead" }, r.words), table(lines, r.steps, { label: title }), h("p", null, h("small", null, says)), h("div", { class: "tools" }, button("Add to report", () => app.keep({ title: `${title}, run ${run.id}`, table: run.table, run: run.id, text: r.words, scope: `Validation rows of split ${run.split.slice(0, 8)}`, notes: [says], method: run.label, columns: lines.map(({ key, label, num: n }) => ({ key, label, num: Boolean(n) })), rows: r.steps.map((s) => Object.fromEntries(lines.map(({ key }) => [key, s[key]]))) }), "text")));
  };
  return h("div", { class: "form", "data-does": "expected" }, h("h3", null, "Categories without training rows"),
    table([{ key: "column", label: "Column", head: true }, { key: "name", label: "Category" }, { key: "words", label: "What the model does", wrap: true }, kept.some((one) => one.why || one.by) && { key: "why", label: "Why", wrap: true, render: (one) => [one.by, one.why].filter(Boolean).join(": ") }].filter(Boolean), kept, { label: "Categories without training rows" }),
    steps.length > 0 && h("div", { class: "row" }, h("small", null, "How good is the rule? A step that is known is left out and compared."), steps.map((c) => button(steps.length > 1 ? `Try it on a known step of ${c}` : "Try it on a known step", () => look(c), "small"))), result);
}

/** What a column says about itself, such as the question of a survey, or undefined. */
export const titleOf = (app, name, column) => app.view.codes?.[name]?.[column]?.title || app.view.titles?.[name]?.[column] || undefined;
/** The same as small words below the name of a column. */
export const saidOf = (app, name, column) => ((title) => title && h("small", { class: "said" }, title))(titleOf(app, name, column));

/** Whether a column can hold codes. `f` are its facts. The server has the last word. */
export const mayName = (app, name, f) => (namesOf(app, name, f.name) || (f.unique > 1 && f.unique <= 200 && !isType(f.type, "decimal"))) && isType(f.type, "whole", "label", "text") && app.view.tables[name].roles[f.name] !== "id" && !namesRows(f.name);

/** "1 First", "1, First", "1 = First" and a tab between them all mean the same, and "0 = None, 1 = Low" on one line too. A line
that is no code with a name is said. `codes` are those of the column, which may hold spaces; `whole` says that all are whole numbers. */
export function pasted(text, codes, whole) {
  const out = new Map(), odd = [], longest = [...codes].sort((a, b) => b.length - a.length);
  const parts = text.split(whole ? /\n|[,;|]\s*(?=[+-]?\d+\s*[=:])/ : /\n|[,;|](?=[^,;|=]+=)/);
  for (const line of parts.map((l) => l.trim().replace(/[,;|]$/, "")).filter(Boolean)) {
    const code = longest.find((c) => line.startsWith(c) && /^\s*[\s,;:=|]/.test(line.slice(c.length))) ?? (whole ? /^[+-]?\d+(?=[\s,;:=|])/ : /^[^=\t]+?(?=\s*[=\t])/).exec(line)?.[0];
    const said = code === undefined ? "" : line.slice(code.length).replace(/^[\s,;:=|]+/, "").trim();
    said ? out.set(whole ? String(Number(code)) : code, said) : odd.push(line);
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

const LEARNED = "As learned", REFUSE = "Refuse such rows", AVERAGE = "The average effect";
const quoted = (codes) => `${codes.slice(0, 5).join(", ")}${codes.length > 5 ? " and more" : ""}`;

/** The dialog that says what a column means: its kind, its list of categories, their order and their names. A category can be in the
list though no row has it. `done` runs after saving. */
export async function openNames(app, name, column, done = () => app.reload()) {
  const r = await app.act("codes", { table: name, column }), words = !isType(app.view.tables[name].types[column], "whole");
  const absent = r.locked ? "Not in the rows to learn from" : "Not in the data", strange = new Map(r.outside.map((o) => [o.value, o]));
  const title = input(r.title, { maxlength: 200 }), boxes = new Map(), complete = checkbox(r.complete, { onchange: () => draw() });
  const boxFor = (code, text = "") => boxes.set(code, input(text, { "aria-label": `Name of ${code}`, maxlength: 200, oninput: () => picture() }));
  for (const c of r.codes) boxFor(c.code, c.name);
  const values = r.codes.map((c) => ({ ...c, rule: { ...r.expected[c.code] } }));
  let kind = r.kind, { middle, compared } = r, more = false, moved = r.ordered;
  let lines = values.filter((c) => !c.reason && !strange.has(c.code)), blank = values.filter((c) => c.reason), beside = values.filter((c) => !c.reason && strange.has(c.code));
  const also = r.alike.map((c) => [c, checkbox()]);
  const said = h("small", { role: "status" }), size = h("p"), tray = h("div", { class: "form" }), place = h("div"), drawn = h("div");
  const called = (code) => boxes.get(code)?.value.trim() || code;
  const without = () => lines.filter((c) => !c.rows);

  /** What a model does with a category that it never learned, as the choices for it. */
  const rules = (c) => {
    const at = lines.indexOf(c), low = lines.slice(0, at).findLast((o) => o.rows), high = lines.slice(at + 1).find((o) => o.rows), near = low ?? high;
    const usual = kind !== "steps" || !near ? AVERAGE : low && high ? `Between ${called(low.code)} and ${called(high.code)}` : `Same as ${called(near.code)}, the nearest step`;
    return [["", usual], ...lines.filter((o) => o.rows).map((o) => [`same:${o.code}`, `Same as ${called(o.code)}`]), ...(usual === AVERAGE ? [] : [["average", AVERAGE]]), ["refuse", REFUSE]];
  };
  const ruled = ({ rule }) => (rule.do === "same" ? `same:${rule.like}` : rule.do === "between" ? "" : rule.do ?? "");
  const meets = (c) => {
    if (c.rows) return LEARNED;
    const options = rules(c);
    if (!options.some(([way]) => way === ruled(c))) c.rule = {}; // the category it was like has gone
    const pick = select(options, ruled(c), (way) => {
      const [does, ...like] = way.split(":");
      c.rule = does ? { ...c.rule, do: does, like: like.join(":") || undefined } : {};
      draw();
      place.querySelector(`select[data-rule="${CSS.escape(c.code)}"]`)?.focus();
    }, { "aria-label": `When a model meets ${c.code}`, "data-rule": c.code });
    if (c.rule.do !== "same") return pick;
    const told = (key, label) => input(c.rule[key] ?? "", { "aria-label": `${label} for ${c.code}`, placeholder: label, maxlength: 200, oninput: (e) => { c.rule[key] = e.target.value; } });
    return h("div", { class: "asked" }, pick, told("why", "Why"), told("by", "Who says so"));
  };

  const picture = () => {
    for (const b of place.querySelectorAll("[data-by]")) b.setAttribute("aria-label", `Move ${called(b.dataset.code)} ${b.dataset.text}`);
    for (const pick of place.querySelectorAll("select[data-rule]")) rules(lines.find((c) => c.code === pick.dataset.rule)).forEach(([, text], i) => { pick.options[i].textContent = text; });
    const rows = lines.slice(0, 12).map((c) => ({ label: called(c.code), value: c.rows }));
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
  // A value with a reason is a blank, so it leaves the order and stands below the others. A category without rows can leave the list.
  const countsAs = (c) => select([["", "A value"], ...Object.entries(r.reasons), ...(c.rows ? [] : [["off", "Take it off the list"]])], c.reason ?? "", (why) => {
    if (why === "off") {
      [lines, blank] = [lines, blank].map((all) => all.filter((b) => b !== c));
      boxes.delete(c.code);
      said.textContent = `${c.code} is off the list.`;
      back();
      return tools.querySelector("button")?.focus();
    }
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

  /** Put a category into the list, before another one or at the end. Numbers keep their own order until somebody changes it. */
  const enlist = (code, text, before) => {
    const known = [...lines, ...blank, ...beside].find((c) => c.code === code), c = known ?? { code, rows: 0, rule: {} };
    beside = beside.filter((b) => b !== c);
    if (!boxes.has(code)) boxFor(code);
    if (text) boxes.get(code).value = text;
    if (lines.includes(c) || blank.includes(c)) return;
    const at = lines.findIndex((l) => l.code === before);
    lines.splice(at < 0 ? lines.length : at, 0, c);
    if (at >= 0) moved = true;
  };
  const shut = () => {
    tray.replaceChildren();
    tray.hidden = true;
  };
  const show = (...body) => {
    tray.hidden = false;
    tray.replaceChildren(h("section", { class: "form" }, body));
    tray.querySelector("input, textarea, select")?.focus();
  };
  // Enter in one of these small forms belongs to it, and never saves the dialog.
  const onEnter = (work) => (e) => { if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); work(); } };

  const addOne = () => {
    const code = input("", { maxlength: 200, ...(words ? {} : { inputmode: "numeric" }) }), text = input("", { maxlength: 200 }), wrong_ = h("p", { role: "alert" });
    let before = "";
    const asks = kind === "steps" && (words || moved) && lines.length > 0;
    const add = () => {
      const given = code.value.trim(), key = words ? given : String(Number(given));
      const why = !given ? "Say the code as the table would have it." : !words && !/^[+-]?\d+$/.test(given) ? `${column} holds whole numbers, so ${given} can't be a code.` : [...lines, ...blank].some((c) => c.code === key) ? `${key} is in the list already.` : "";
      wrong_.textContent = why;
      if (why) return code.focus();
      enlist(key, text.value.trim(), before);
      shut();
      back();
      said.textContent = `${called(key)} is in the list. Nothing is kept before you save.`;
      boxes.get(key)?.focus();
    };
    show(h("h3", null, "Add a category"), h("div", { class: "row", onkeydown: onEnter(add) }, field(words ? "Value" : "Code", code), field("Name", text), asks && field("Place", select([["", "At the end"], ...lines.map((c) => [c.code, `Before ${called(c.code)}`])], "", (v) => { before = v; }))),
      wrong_, h("div", { class: "row" }, button("Add it", add), button("Cancel", shut, "text")));
  };

  /** A list from a file or from the clipboard beside the one here: what is new, and every name that is another one. */
  const compare = (names, from, about = []) => {
    const now = new Map([...lines, ...blank].map((c) => [c.code, boxes.get(c.code).value.trim()]));
    const fresh = [...names].filter(([code]) => !now.has(code) && !strange.has(code)), other = [...names].filter(([code, text]) => now.get(code) && now.get(code) !== text).map(([code, text]) => ({ code, mine: now.get(code), theirs: text, take: "theirs" }));
    const rest = [...now.keys()].filter((code) => !names.has(code)), away = fresh.map(([code, text]) => `${code} ${text}`);
    const holder = h("div");
    const lay = () => holder.replaceChildren(table([
      { key: "code", label: words ? "Value" : "Code", head: true }, { key: "mine", label: "Name here" }, { key: "theirs", label: `Name in ${from}` },
      { key: "take", label: "Use", render: (one) => select([["theirs", one.theirs], ["mine", one.mine]], one.take, (v) => { one.take = v; }, { "aria-label": `Name for ${one.code}` }) },
    ], other, { label: "Names that differ" }));
    const all = (take) => { for (const one of other) one.take = take; lay(); };
    lay();
    show(h("h3", null, `What ${from} says`), h("p", null, [`It names ${plural(names.size, "value")}.`, away.length ? `${away.length} ${away.length === 1 ? "is" : "are"} ${absent.toLowerCase()} and will be added: ${quoted(away)}.` : "", rest.length ? `It does not name ${quoted(rest)}.` : ""].filter(Boolean).join(" ")), about,
      other.length > 0 && h("div", { class: "notice warn" }, h("p", null, `${plural(other.length, "name")} ${other.length === 1 ? "differs" : "differ"} from what is here.`), holder, other.length > 1 && h("div", { class: "row" }, button(`All from ${from}`, () => all("theirs"), "small"), button("Keep all of mine", () => all("mine"), "small"))),
      h("div", { class: "row" }, button("Use this list", () => {
        const kept = new Map(other.filter((one) => one.take === "mine").map((one) => [one.code, one.mine]));
        let before = [...names.keys()], added = 0;
        for (const [code, text] of names) {
          const next = before.slice(before.indexOf(code) + 1).find((c) => lines.some((l) => l.code === c)); // its place among the ones that are here
          added += !now.has(code);
          enlist(code, kept.get(code) ?? text, (words || moved) && kind === "steps" ? next : undefined);
        }
        shut();
        back();
        said.textContent = `${plural(names.size - kept.size, "name")} filled in${added ? `, ${added} added to the list` : ""}. Nothing is kept before you save.`;
        tools.querySelector("button")?.focus();
      }), button("Cancel", shut, "text")));
  };
  const paste = () => {
    const text = h("textarea", { rows: 4, spellcheck: "false" }), odd_ = h("p", { role: "alert" });
    show(h("h3", null, "Paste a list"), field("One value with its name in each line", text, "Such as: 0 = None, 1 = Low, 2 = Mild"), odd_, h("div", { class: "row" }, button("Compare", () => {
      const { out, odd } = pasted(text.value, boxes.keys(), !words), left = odd.length ? `Not understood: ${odd.slice(0, 3).join("; ")}.` : "";
      if (out.size) return compare(out, "the pasted list", left ? [notice("warn", left)] : []);
      odd_.textContent = left || "Paste the list first.";
      text.focus();
    }), button("Cancel", shut, "text")));
  };
  const fromFile = () => {
    const file = h("input", { type: "file", accept: ".csv,.tsv,.txt,.xlsx" }), told = h("div", { role: "status" });
    show(h("h3", null, "Names from a file"), field("File with names", file, "A table with the columns column, code and name, or a data dictionary of REDCap."), told, h("div", { class: "row" }, button("Compare", async () => {
      if (!file.files.length) return file.focus();
      const sent = await upload(app.id, file.files[0], (text) => { told.textContent = text; });
      if (!sent) return;
      const found = await app.act("names_from_file", { table: name, upload: sent.upload, column }), mine = found.given[column];
      if (!mine) return told.replaceChildren(notice("warn", found.left_out[0]?.why ?? `${file.files[0].name} has no names for ${column}.`));
      if (!title.value.trim() && mine.title) title.value = mine.title;
      compare(new Map(mine.names), "the file");
    }), button("Cancel", shut, "text")));
  };
  const tools = h("div", { class: "row" }, button("Add a category", addOne, "small"), button("Names from a file", fromFile, "small"), button("Paste a list", paste, "small"), tick("This list is complete", complete));

  const draw = () => {
    const steps = kind === "steps" && lines.length > 1, two = kind === "yes_no" && lines.length === 2, free = NUMBERS.includes(kind), none = free ? [] : without();
    tools.hidden = tray.hidden = size.hidden = free;
    tray.hidden ||= !tray.firstChild;
    size.textContent = `${lines.length === 1 ? "1 category" : `${lines.length} categories`}${none.length ? `, ${none.length} of them ${absent.toLowerCase()}` : ""}.`;
    const row = (c) => beside.includes(c);
    place.replaceChildren(...[
      table([
        steps && { key: "order", label: "Order", render: (c) => !c.reason && !row(c) && h("span", { class: "row" }, arrow(c, -1, "up"), arrow(c, 1, "down")) },
        { key: "code", label: words ? "Value" : "Code", head: true }, { key: "rows", label: "Rows", num: true, render: (c) => (c.rows ? c.rows.toLocaleString("en-US") : h("small", null, absent)) },
        { key: "box", label: "Name", render: (c) => (row(c) ? h("small", null, `Not in the list.${strange.get(c.code).closest ? ` Close to ${called(strange.get(c.code).closest)}.` : ""}`) : boxes.get(c.code)) },
        none.length > 0 && { key: "rule", label: "When a model meets it", render: (c) => (c.reason ? "A blank" : row(c) ? "A new label" : meets(c)) },
        { key: "reason", label: "Counts as", render: (c) => (row(c) ? button("Add to the list", () => { enlist(c.code); back(); boxes.get(c.code).focus(); }, "small", { "aria-label": `Add ${c.code} to the list` }) : countsAs(c)) },
      ], [...lines, ...blank, ...beside], { label: `Values of ${column}` }),
      !free && beside.length > 0 && notice(complete.checked ? "warn" : "beside", `${plural(beside.length, "value")} ${beside.length === 1 ? "is" : "are"} not in the list, in ${plural(beside.reduce((n, c) => n + c.rows, 0), "row")}. ${complete.checked ? "The list is complete, so they count as mistakes. The Clean page offers to repair them." : "That may be right or a mistake. If the list is complete, tick it above."}`),
      steps && h("div", { class: "row" }, h("small", null, "From the lowest at the top to the highest."), button("Turn round", () => { lines.reverse(); moved = true; draw(); }, "text")),
      two && field("The yes", select(lines.map((c) => [c.code, called(c.code)]), lines[1].code, (code) => { if (lines[0].code === code) lines.reverse(); moved = true; draw(); })),
      !free && lines.length > 1 && choices(steps),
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
    const free = NUMBERS.includes(kind), names = Object.fromEntries([...lines, ...blank].map((c) => [c.code, boxes.get(c.code).value.trim()]).filter(([, text]) => text));
    const order = (kind === "steps" && (moved || words)) || kind === "yes_no" ? lines.map((c) => c.code) : [], holds = (code, among) => (among.some((c) => c.code === code) ? code : ""), given = { names, kind, order, middle: kind === "steps" ? holds(middle, lines.slice(1, -1)) : "", compared: free ? "" : holds(compared, lines), reasons: Object.fromEntries(blank.map((c) => [c.code, c.reason])) };
    // Whatever stands in the list by itself, without a name or a place, is kept there by an empty rule.
    const rule = ({ rule: { do: does, like, why, by } }) => Object.fromEntries(Object.entries({ do: does, like, why: does && why?.trim(), by: does && by?.trim() }).filter(([, v]) => v));
    if (!free) Object.assign(given, { complete: complete.checked, expected: Object.fromEntries(lines.filter((c) => !c.rows || complete.checked || beside.length).map((c) => [c.code, c.rows ? {} : rule(c)])) });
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
    h("div", { class: "pair meaning" }, h("div", { class: "form" }, kinds.node), h("div", { class: "form" }, size, tools, tray, place, drawn)),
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
      key ? h("p", null, `${plural(Object.keys(r.named).length, "column")} will get names: ${Object.keys(r.named).slice(0, 8).join(", ")}${Object.keys(r.named).length > 8 ? " and more" : ""}.`) : h("p", null, "Nothing in this file fits the table."),
      r.notes.length > 0 && notice("beside", r.notes.join(" "))].filter(Boolean));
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
