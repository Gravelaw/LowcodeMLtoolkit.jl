// Rows that are nearly the same, such as a person who is there twice. The server finds pairs (near.py), a person says
// which of them are the same. Choices on the left, pairs side by side on the right. No row is changed here.
import { asStored, button, checkbox, closer, dialog, empty, field, fold, form, h, input, list, notice, num, plural, problem, progress, section, select, split, step, table, tell, tick, toast } from "./core.js";
import { brief } from "./columns.js";
import { openClean } from "./pages-quality.js";

const KINDS = [["", "Not compared"], ["name", "As a name"], ["date", "As a date"], ["code", "As a code"], ["number", "As a number"]];
const ANSWERS = [["same", "Same"], ["different", "Different"], ["unsure", "Not sure"]];
const ALIKE = { very: "Very alike", perhaps: "Perhaps the same", little: "Little alike" };
const AT_ONCE = 20; // pairs drawn at first, and with each "Show more"
/** Pairs that are little alike come only when somebody asks for them. */
const first = (r) => Math.min(AT_ONCE, r.pairs.filter((p) => p.alike !== "little").length);

// What was answered and not saved yet stays while the app is open, also when the page is drawn anew.
const drafts = new Map();
/** Whether closing the tab would lose answers. */
export const unsavedPairs = () => [...drafts.values()].some((one) => one.said.size);

export function nearPage(app, name) {
  const info = app.view.tables[name], key = JSON.stringify([app.id, name]);
  if (!drafts.has(key)) drafts.set(key, { compare: null, together: null, id: null, said: new Map(), saved: null });
  const mine = drafts.get(key);
  const settings = h("div", { class: "part" }), saving = h("div", { class: "stay" }), answer = h("div", { class: "says" }), { node: stage, say } = progress();
  let found = null, shown = 0, asked = 0;

  async function look() {
    const now = ++asked;
    answer.style.opacity = 0.45;
    try {
      const r = await app.run("near", { table: name, compare: mine.compare, together: mine.together, id: mine.id }, `Look for nearly the same records in ${name}`, { always: true, say });
      if (now !== asked) return;
      if (!r) return answer.replaceChildren(empty("Stopped", h("p", null, button("Look again", look, "main"))));
      found = r;
      shown = first(r);
      drawSettings();
      draw();
      tell(sentence());
    } catch (error) {
      if (now !== asked) return;
      answer.replaceChildren(problem(error));
      if (!found) drawSettings();
    } finally {
      if (now === asked) {
        say("");
        answer.style.opacity = 1;
      }
    }
  }

  // ---- left: what is compared, and the answers

  function drawSettings() {
    const columns = Object.keys(found?.columns ?? {}), kinds = { ...(mine.compare ?? found?.compare) };
    const boxes = columns.map((c) => field(c, select(KINDS.filter(([k]) => !["date", "number"].includes(k) || k === found.columns[c] || k === kinds[c]), kinds[c] ?? "", (kind) => (kind ? (kinds[c] = kind) : delete kinds[c]))));
    // Which rows are compared at all. Each way says how many pairs it makes, so that nobody waits for nothing.
    const ways = (found?.ways ?? []).map((w) => ({ way: { column: w.column, ...(w.letters ? { letters: w.letters } : {}) }, pairs: w.pairs, box: checkbox(found.together.some((t) => t.column === w.column && (t.letters ?? 0) === (w.letters ?? 0))) }));
    const id = found?.naming.length > 1 && select(found.naming, found.id, null, { disabled: Object.values(found.answered).some(Boolean) });
    settings.replaceChildren(step(1, "What is compared?", h("span", null, brief(Object.keys(found?.compare ?? {})))), columns.length ? form("Look for pairs", () => {
      if (!Object.keys(kinds).length) throw new Error("Compare at least one column.");
      const chosen = ways.filter((w) => w.box.checked).map((w) => w.way), other = JSON.stringify(kinds) !== JSON.stringify(found.compare);
      // Other columns have other ways, which the server finds.
      Object.assign(mine, { compare: { ...kinds }, together: other || !chosen.length ? null : chosen, id: id ? id.value : null });
      return look();
    }, fold("Columns", ...boxes),
    fold("Which rows are compared", h("small", null, "Rows are compared when they are the same in at least one of these. More pairs take longer; at most 5 million are possible."), ...ways.map((w) => tick([w.way.letters ? `First ${w.way.letters} letters of ${w.way.column} ` : `${w.way.column} `, h("small", null, plural(w.pairs, "pair"))], w.box))),
    id && field("Column that names each row", id, "Your answers are kept by it, so that they also hold for a newer file.")) : h("p", null, "No column here can be compared."));
    drawSaving();
  }
  function drawSaving() {
    const count = (kind) => [...mine.said.values()].filter((s) => s.kind === kind).length, before = found?.answered ?? {}, any = Object.values(before).some(Boolean);
    const words = (of) => ANSWERS.map(([kind, word]) => of(kind) && `${num(of(kind))} ${word.toLowerCase()}`).filter(Boolean).join(", ");
    saving.replaceChildren(...[
      step(2, "Your answers", h("span", null, mine.said.size ? words(count) : "None yet")),
      h("p", { role: "status" }, mine.said.size ? `Not saved yet: ${words(count)}.` : any ? `Saved: ${words((k) => before[k])}.` : "Answer some pairs on the right."),
      count("same") > 0 && h("p", null, h("small", null, "Same merges nothing yet. It only gives these rows one value in a new column. Merging is the next step, when you want it.")),
      mine.said.size > 0 && app.view.split?.table === name && !app.view.split.stale && notice("warn", "Test rows are already set aside. After saving you have to set them aside again."),
      mine.said.size > 0 && form("Save the answers", save),
      any && h("div", { class: "row" }, button("See or take back answers…", judged, "text")),
      !mine.said.size && before.same > 0 && info.derived.includes(found.name) && !info.steps.some((s) => s.op === "dedupe" && s.columns?.includes(found.name)) && h("div", { class: "row" }, button("Merge the same rows…", () => openClean(app, name, [found.name], "dedupe"))),
    ].filter(Boolean));
  }
  async function save() {
    const of = (kind) => [...mine.said.values()].filter((s) => s.kind === kind).map((s) => s.ids);
    const r = await app.act("answer_near", { table: name, id: found.id, same: of("same"), different: of("different"), unsure: of("unsure"), revision: app.view.revision });
    mine.said.clear();
    mine.id = found.id;
    toast(r.name ? `Saved. ${r.name} is the same for ${plural(r.rows, "row")} in ${plural(r.groups, "group")}.${r.group ? " It has the use Group." : ""}${r.note ? ` ${r.note}` : ""}` : "Saved. No rows are the same so far.");
    await app.reload();
  }
  /** What was answered before, with a way to take it back. */
  function judged() {
    const lines = found.judged.map((j) => ({ ...j, box: checkbox(false, { "aria-label": `Take back ${j.ids.join(" and ")}` }) }));
    const { close } = dialog("Your answers", form("Take back the ticked answers", async () => {
      const forget = lines.filter((l) => l.box.checked).map((l) => l.ids);
      if (!forget.length) throw new Error("Tick at least one answer.");
      await app.act("answer_near", { table: name, id: found.id, forget, revision: app.view.revision });
      close();
      toast(`${plural(forget.length, "answer")} taken back.`);
      await app.reload();
    }, h("div", { class: "row" }, button("Tick all", () => lines.forEach((l) => (l.box.checked = true)), "text")),
    table([{ key: "box", label: "", render: (l) => l.box }, { key: "ids", label: "Rows", head: true, render: (l) => l.ids.join(" and ") }, { key: "answer", label: "Answer", render: (l) => ANSWERS.find(([k]) => k === l.answer)[1] }], lines, { label: "Your answers" })), [closer("Cancel")]);
  }

  // ---- right: the pairs

  const sentence = () => (found.likely + found.perhaps ? `${found.likely ? plural(found.likely, "pair") : "No pair"} ${found.likely < 2 ? "is" : "are"} very alike, ${num(found.perhaps)} perhaps the same.` : found.answered.same + found.answered.different + found.answered.unsure ? "No more pairs are alike." : "No rows are nearly the same.");
  function draw() {
    const { pairs } = found, more = h("div", { class: "row" });
    const holder = h("div", { class: "says" }, pairs.slice(0, shown).map(pairOf));
    const drawMore = () => more.replaceChildren(...[shown < pairs.length && button(pairs[shown].alike === "little" ? "Show pairs that are little alike" : "Show more pairs", () => {
      const from = shown;
      shown += AT_ONCE;
      holder.append(...pairs.slice(from, shown).map((p, i) => pairOf(p, from + i)));
      drawMore();
      holder.children[from].querySelector("button")?.focus();
    }), shown >= pairs.length && found.left > pairs.length && h("small", null, `${num(found.left - pairs.length)} pairs that are less alike are not shown. Save your answers to see the next ones.`)].filter(Boolean));
    drawMore();
    answer.replaceChildren(...[
      h("p", { class: "lead" }, sentence()),
      h("p", null, h("small", null, `Looked at ${found.note}, ${plural(found.compared, "pair")} compared. The most alike come first.`)),
      found.equal > 0 && notice("info", `${plural(found.equal, "row")} ${found.equal === 1 ? "is" : "are"} the same as an earlier one in everything but ${found.id}, so ${found.equal === 1 ? "it is" : "they are"} not among these pairs.`, button("Remove repeated rows…", () => openClean(app, name, found.others, "dedupe"))),
      found.hidden && h("p", null, "Test rows are set aside. A pair with one of them cannot be shown, so look for the same records before you do that."),
      shown > 0 && notice("warn", "Twins and other members of one family look very alike here. Look at the first name and the date of birth before you answer Same."),
      pairs.length > 0 && !found.id && notice("warn", "No column is different in every row, so your answers could not be kept. Add a column that numbers the rows first."),
      holder, more,
    ].filter(Boolean));
  }
  function pairOf(pair, at) {
    const id = pair.ids && JSON.stringify(pair.ids), names = pair.ids ?? ["First row", "Second row"], title = pair.ids ? `${names[0]} and ${names[1]}` : `Pair ${at + 1}`;
    const cell = (v) => (v == null ? h("i", null, "blank") : v === true ? "yes" : v === false ? "no" : asStored(v));
    const buttons = ANSWERS.map(([kind, word]) => button(word, () => {
      if (mine.said.get(id)?.kind === kind) mine.said.delete(id); // a second click takes it back
      else mine.said.set(id, { kind, ids: pair.ids });
      mark();
      drawSaving();
    }, "", { "aria-label": `${word}: ${title}` }));
    const mark = () => buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(mine.said.get(id)?.kind === ANSWERS[i][0])));
    mark();
    const differs = (v) => (v.is ? v.is !== "same" : JSON.stringify(v.values[0]) !== JSON.stringify(v.values[1]));
    return section(title, h("small", null, ALIKE[pair.alike]),
      table([{ key: "column", label: "Column", head: true }, ...[0, 1].map((i) => ({ key: `v${i}`, label: String(names[i]), wrap: true, render: (v) => (differs(v) ? h("b", null, cell(v.values[i])) : cell(v.values[i])) })), { key: "is", label: "Is it the same?", render: (v) => (v.is && v.is !== "same" ? { nearly: "Nearly", different: "No", blank: "Blank" }[v.is] : v.is ? "Yes" : "Not compared") }], pair.values, { label: title }),
      pair.ids && h("div", { class: "row turns", role: "group", "aria-label": `Is it the same? ${title}` }, buttons));
  }

  look();
  return split([settings, saving], [stage, answer]);
}
