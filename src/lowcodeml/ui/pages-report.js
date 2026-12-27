// Report: the results someone chose to keep, a comment on each, and one HTML file to send.
import { blob, button, checkbox, closer, copyText, del, dialog, empty, field, fold, form, get, h, input, list, more, notice, num, plural, post, put, save, section, select, split, table, tell, tick, toast, url } from "./core.js";
import { bars } from "./charts.js";
import { copyPicture, drawn, enliven, picture } from "./chart-file.js";
import { addHere, blockPart, nameOf, outdated, saved, settled } from "./report-blocks.js";
import { besidePart, drawUpdates, updateButton, updatesPart } from "./report-update.js";
import { copyForWord, howPart, reportActions } from "./report-more.js";

export { unsavedWords } from "./report-blocks.js";

const liveImage = (f, about) => {
  const svg = drawn(f.image, about?.alt ?? f.title);
  if (svg) enliven(svg);
  return svg;
};

/** The number and sentence of a picture, or of a table without one. "Change" puts your own sentence in its place. */
function caption(app, f, part, about) {
  const name = about.figure ?? about.table, box = h("div", { class: "form" });
  const show = (sentence) => {
    const change = button("Change", edit, "text", { "aria-label": `Change the caption of ${name}` });
    box.replaceChildren(h("p", null, h("small", null, h("b", null, `${name}.`), ` ${sentence} `), change));
    return change;
  };
  function edit() {
    const words = input(sentence()), of = part < 0 ? {} : { part };
    const keep = async (text) => {
      await put(`${app.home()}/findings/${url(f.id)}/caption`, { caption: text, ...of });
      const { findings, focus } = { findings: await get(`${app.home()}/findings`), focus: box.contains(document.activeElement) };
      Object.assign(about, findings.find((one) => one.id === f.id)?.about[part + 1]);
      const change = show(sentence());
      if (focus) change.focus();
      tell(`Caption of ${name}: ${sentence()}`);
    };
    box.replaceChildren(form("Save the caption", () => keep(words.value), field(`Caption of ${name}`, words, "One sentence with the main message."), button("Use the program's caption", () => keep(""), "text")));
    words.focus();
  }
  const sentence = () => (about.figure ? about.about : about.caption);
  show(sentence());
  return box;
}

/** Where a result comes from: the tables as they were, the rows it used and the method. */
function sourceOf(f) {
  const made = Object.entries(f.made ?? {}).map(([name, { rows, steps, file, left_out: left, made_blank: blank = {}, came_from: from = [] }]) => `Table ${name}${rows == null ? "" : ` with ${plural(rows, "row")}`}${file ? ` from ${file}${left ? ` (${plural(left, "line")} left out)` : ""}` : ""}, ${steps.length ? `after these steps: ${steps.join("; ")}` : "without cleaning steps"}${Object.keys(blank).length ? `. Accepted as blanks at the import: ${Object.entries(blank).map(([c, n]) => `${c}, ${plural(n, "value")}`).join("; ")}` : ""}${from.length ? `. ${from.join(" ").replace(/[.]$/, "")}` : ""}`);
  // "all 420 rows" says nothing new beside a table with 420 rows.
  const all = Object.entries(f.made ?? {}).flatMap(([name, { rows }]) => (rows == null ? [] : [`all ${plural(rows, "row")}`, `${name}: all ${plural(rows, "row")}`]));
  const scope = (f.scope ?? "").split("; ").filter((one) => one && !all.includes(one)).join("; ");
  return [...(made.length ? made : [f.table && `Table ${f.table}`]), /^(all|rows|the) /.test(scope) ? scope[0].toUpperCase() + scope.slice(1) : scope, f.method].filter(Boolean).map((one) => one.replace(/[.]$/, "")).join(". ") + ".";
}
// Results that were kept earlier name a button that a reader of the file does not have.
const careful = (f) => f.notes?.length > 0 && `Read with care: ${f.notes.join(" ").replaceAll(" 'Clean this table' can repair it.", "")}`;

const cautions = (f) => (f.said ? [...f.said.shown.map((one) => h("p", { class: "warn" }, one)), f.said.folded.length > 0 && fold(plural(f.said.folded.length, "more note"), list(f.said.folded))] : [careful(f) && h("p", { class: "warn" }, careful(f))]);

export async function reportPage(app) {
  await settled(); // words from the visit before, or the page would show the ones they replace
  const home = app.home(), [first, words, reports, how] = await Promise.all([get(`${home}/findings`), get(`${home}/report`), get(`${home}/reports`), get(`${home}/report/methods`)]);
  const missing = first.filter((f) => !f.block).flatMap((f) => [f, ...(f.more ?? [])].flatMap((part, i) => (!part.image && part.draw ? [draw(app, f, part, i - 1)] : [])));
  const updated = await drawUpdates(app, first);
  // A new picture gets a number, and every one after it another number.
  const findings = updated || (missing.length && (await Promise.all(missing)).every(Boolean)) ? await get(`${home}/findings`) : first;
  const usual = `${app.id}: findings`, actions = reportActions(app, reports, words.title || usual);
  if (!findings.length) return { title: "Report", actions, body: [empty("Your report is empty", h("p", null, "Press “Add to report” on a chart or a test in ", h("a", { href: app.address("explore") }, "Explore"), " to keep it here.")), addHere(app, 0)] };
  const title = input(), summary = h("textarea", { rows: 5 });
  let known = words;
  const keep = (name) => async (now, before) => {
    known = await put(`${home}/report`, { [name]: now, before: { [name]: name === "title" && before === usual ? known.title ?? "" : before } });
  };
  saved(title, [app.id, "title"], words.title || usual, keep("title"));
  saved(summary, [app.id, "summary"], words.summary ?? "", keep("summary"));
  const theirs = (name) => (words.by_assistant?.includes(name) ? "Written by an assistant, and marked as such in the file until you change it." : undefined);
  const style = select([["plain", "Plain"], ["paper", "As in a paper"]], words.style ?? "plain", async (now) => {
    await put(`${home}/report`, { style: now });
    toast("Saved.");
  });
  const former = checkbox(words.former === "show", { onchange: async () => {
    await put(`${home}/report`, { former: former.checked ? "show" : "hide" });
    toast("Saved.");
  } });
  const small = (text) => text && h("p", null, h("small", null, text));
  const numbers = (f, about) => f.rows && fold(`${about.table ?? "Numbers"}${f.rows_total > f.rows.length ? `, the first ${num(f.rows.length)} of ${num(f.rows_total)} rows` : about.figure ? `: the numbers behind ${about.figure}` : ""}`, table(f.columns.map((c) => (c.each ? { ...c, render: (r) => num(r[c.key]) } : c)), f.rows, { label: f.title }));
  return {
    title: "Report",
    about: "The results you kept, with your words, as one file to send.",
    actions,
    body: split(form("Save as HTML", async () => {
      await settled();
      await whatItHolds(app, `${title.value.replace(/[^\w -]+/g, "").trim() || "report"}.html`);
    }, field("Title", title, theirs("title")), field("Summary", summary, theirs("summary") ?? "For people who read nothing else."), words.summary_outdated && outdated(app, () => put(`${home}/report`, { summary: words.summary })), field("Numbers in the file", style, "As in a paper: 12 of 48 (25%), mean (SD), P = 0.03."), findings.some((f) => f.former) && tick("Show the numbers from before an update", former), h("small", null, "All are saved when you leave the box. The file opens in any browser, works offline and prints to PDF.")),
    [updatesPart(app, findings), addHere(app, 0), findings.map((f, place) => {
      const name = nameOf(f), by = (step, words) => findings[place + step] && button(words, () => move(app, findings, place, step), "text", { "aria-label": `Move ${name} ${words.toLowerCase()}` });
      const tools = [by(-1, "Up"), by(1, "Down"), button("Remove", () => remove(app, f, place), "text", { "aria-label": `Remove ${name}` })].filter(Boolean);
      return [f.block ? blockPart(app, f, tools) : resultPart(app, f, [...tools, ...more(button("Copy for Word", () => copyForWord(app, f)), f.image && button("Copy the picture", () => copyPicture(f.image, f)), f.can_update !== false && f.request && !f.update && updateButton(app, f, "Work it out again"))], { small, numbers }), addHere(app, place + 1, name)];
    }), howPart(app, how)]),
  };
}

/** One kept result. */
function resultPart(app, f, tools, { small, numbers }) {
  const address = `${app.home()}/findings/${url(f.id)}/comment`, comment = saved(h("textarea", { rows: 2 }), [app.id, f.id], f.comment ?? "", async (now, before) => {
    await put(address, { comment: now, before });
    f.comment = now;
  });
  return section(f.title, tools, f.changed && !f.update && notice("warn", f.changed, f.can_update ? h("div", { class: "row" }, updateButton(app, f)) : h("p", null, h("small", null, f.why_not))), f.update && besidePart(app, f), h("p", null, f.text), ...cautions(f), f.image && liveImage(f, f.about[0]), small(f.note), (f.about[0].figure ?? f.about[0].table) && caption(app, f, -1, f.about[0]), numbers(f, f.about[0]),
    (f.more ?? []).map((part, i) => h("div", { class: "form" }, h("h3", null, part.title), part.text && h("p", null, part.text), part.image && liveImage(part, f.about[i + 1]), small(part.note), (f.about[i + 1].figure ?? f.about[i + 1].table) && caption(app, f, i, f.about[i + 1]), numbers(part, f.about[i + 1]))),
    small(sourceOf(f)), f.code && fold("Code to repeat it", h("pre", null, f.code), h("p", null, button("Copy code", () => copyText(f.code), "text"))),
    h("div", { style: { "max-width": "640px" } }, field("Your comment", comment, "Saved when you leave the box."), f.outdated && outdated(app, () => put(address, { comment: f.comment }))));
}

const LEAVE = { rows: ["Leave out the values", "Keep them"], groups: ["Hide the numbers", "Keep them"] };

/**
 * Before the file is saved: which results show single rows or small groups, with one choice beside each. The choices
 * are kept, so the next file and the command line follow them.
 */
export async function whatItHolds(app, file, { of, write } = {}) {
  const home = app.home(), entries = h("div", { class: "form" }), picks = new Map();
  let found = of ? await post(`${home}/holds`, { findings: of }) : await get(`${home}/holds`);
  const { warnings } = of ? { warnings: [] } : await get(`${home}/editions`);
  const smallest = input(String(found.smallest), { type: "number", min: 3, max: 20, required: true });
  const steps = checkbox(found.steps === "hide"), sql = checkbox(found.sql === "hide");
  const draw = () => {
    entries.replaceChildren(...(found.entries.length ? found.entries.flatMap((one) => ["rows", "groups"].filter((what) => one[what]).map((what) => {
      const key = `${one.id ?? one.place} ${what}`, box = select([["hide", LEAVE[what][0]], ["keep", LEAVE[what][1]]], picks.get(key) ?? one.choice[what] ?? "hide", (v) => picks.set(key, v), { "aria-label": `${one.title}: ${one[what].said}` });
      return h("div", null, h("p", null, h("b", null, one.title), ": ", one[what].said, "."), box);
    })) : [h("p", null, `Only totals and groups of ${found.smallest} or more.`)]));
  };
  const choices = () => {
    const results = {};
    for (const one of found.entries) for (const what of ["rows", "groups"]) if (one[what]) (results[one.id] ??= {})[what] = picks.get(`${one.id ?? one.place} ${what}`) ?? one.choice[what] ?? "hide";
    return results;
  };
  // Another limit finds other groups, so the list is made anew.
  smallest.addEventListener("change", async () => {
    if (!smallest.checkValidity()) return;
    await put(`${home}/holds`, { choices: { smallest: Number(smallest.value) } });
    found = of ? await post(`${home}/holds`, { findings: of }) : await get(`${home}/holds`);
    draw();
    tell(found.said.join(" "));
  });
  draw();
  const { close } = dialog("What this file holds", form("Save the file", async () => {
    await put(`${home}/holds`, { choices: { smallest: Number(smallest.value), steps: steps.checked ? "hide" : "keep", sql: sql.checked ? "hide" : "keep", ...(!of && { results: choices() }) } });
    save(await (write ? write(choices()) : post(`${home}/editions`).then((e) => blob(`${home}/editions/${e.number}`))), file);
    close();
    toast(`${of ? "Page" : "Report"} saved to your downloads.`);
  }, warnings.map((w) => notice("warn", w)), entries,
  found.entries.length > 0 && h("small", null, "What is left out of the file stays in the project. A picture keeps its marks, so their place can still be read roughly. A picture of small groups is left out."),
  fold("More choices", field("Smallest group that is shown", smallest, "From 3 to 20. It counts people where a column of the table has the use Group, and rows elsewhere."),
    found.with_steps > 0 && tick("Leave out the values typed in steps and filters", steps), found.with_sql > 0 && tick("Leave out the text of SQL queries", sql)),
  h("small", null, `${found.tests ? `${plural(found.tests, "statistical test")} of this project ${found.tests === 1 ? "is" : "are"} listed at the end. ` : ""}Your own title, summary and comments are not checked.`)), [closer("Cancel")]);
}

/** A result that was added outside the browser has numbers and no picture. It gets one here, which is then kept. */
function draw(app, f, part, at) {
  const { label, value } = part.draw, name = part.columns.find((c) => c.key === value)?.label ?? value;
  const svg = bars(name, part.rows.map((r) => ({ label: String(r[label] ?? "blank"), value: r[value] })));
  part.image = picture(svg, null, { wide: 640, tips: true });
  part.note ??= part.draw.note;
  return put(`${app.home()}/findings/${url(f.id)}/image`, { image: part.image, ...(at >= 0 && { part: at }) }).catch(() => null); // it is drawn again next time
}

async function move(app, findings, place, step) {
  const seen = findings.map((f) => f.id), order = [...seen];
  [order[place], order[place + step]] = [order[place + step], order[place]];
  await settled();
  try {
    await put(`${app.home()}/findings`, { order, seen });
    tell(`Moved ${step < 0 ? "up" : "down"}: ${nameOf(findings[place])}. It is number ${place + step + 1} of ${seen.length}.`);
  } catch (error) {
    toast(error.message, true);
  }
  app.reload();
}

async function remove(app, f, place) {
  const home = app.home(), id = app.id, address = `${home}/findings/${url(f.id)}`;
  await settled(); // the comment, or it would arrive after the result is gone and bring it back
  await del(address);
  toast("Removed from the report.", false, { words: "Undo", act: async () => {
    const { count } = await put(`${address}?at=${place}`, f);
    if (app.id !== id) return;
    app.view.findings = count;
    app.page === "report" ? app.reload() : app.menu();
  } });
  app.reload();
}
