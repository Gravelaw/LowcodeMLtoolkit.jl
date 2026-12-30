// What to predict, which columns to learn from, and the test rows: one dialog with three steps, opened from the Data page.
import { busy, button, chain, dayAndClock, dialog, field, fold, h, input, madeDates, notice, num, plural, problem, progress, select, table as list, tell, toast, typeWords, isType } from "./core.js";
import { brief, columnPicker } from "./columns.js";
import { rareWords } from "./limit.js";
import { thenNext } from "./keys.js";
import { likelyEvent } from "./pages-survival.js";
import { datesLink } from "./pages-watched.js";
import { splitForm } from "./pages-model.js";
import { factsOf, QUICK } from "./pages-data.js";
import { asOneMoment, cleanFirst, formulaName, foundWords, lookThrough } from "./pages-clean.js";

const PURPOSE = { classification: "an outcome or a category", regression: "a number", forecasting: "the next days, weeks or months", survival: "how long until something happens" };
/** Uses that are not inputs, because the column has another job. */
const WHEN = [["", "Do not use it"], ["ahead", "In advance"], ["until_now", "Only afterwards"], ["fixed", "It never changes in a series"]];
const OTHER_JOBS = { event: "says if it happened", id: "tells rows apart", group: "keeps rows together", time: "gives the order in time", weight: "says how much a row counts" };
/** Findings that make a column a bad input, worst first: [what is wrong, what to think about]. */
const DOUBTS = {
  answer: ["may give away the answer", ""],
  id: ["tells rows apart, yet goes with the answer", "The order of the rows may give the answer away."],
  identifier: ["different in almost every row", "There is nothing to learn that also holds for new rows."],
  constant: ["the same in every row", "There is nothing to learn from it."],
  empty: ["empty", "There is nothing to learn from it."],
};

export const targetOf = (info) => Object.keys(info.roles).find((c) => info.roles[c] === "target");
/** The columns a model learns from when nobody says otherwise. `feature_choice` in training.py does the same. */
export const inputsOf = (info) => [...Object.keys(info.types), ...info.derived].filter((c) => info.roles[c] === "feature" || (!info.roles[c] && !isType(info.types[c], "text") && !info.left_out[c]));
/** Why a column is no input by itself. The reasons come from `left_out` in data.py. */
const LEFT_OUT = { empty: "empty", "names rows": "names the rows", "row number": "counts the rows", "table name": "names the table", "same rows": "worked out from the same rows as the answer" };

/**
 * Columns that may give the answer away, each as a question with two answers. found: [{column, evidence}];
 * yes and no: what to do with a list of columns.
 */
export function leakQuestions(goal, found, yes, no) {
  // The link to the next step leads to the question, never to one of the answers: one more Enter would give it.
  const ask = (columns, why) => h("li", { "data-does": "answer", tabindex: -1 }, h("div", null, h("b", null, `Do you know ${brief(columns)} before ${goal}?`), h("small", null, `${why} If you only learn it afterwards, scores look great now and the model fails later.`)),
    h("div", { class: "tools" }, button("Yes, I know it before", () => yes(columns), "", { "aria-label": `Yes, I know ${brief(columns)} before` }), button("No, leave it out", () => no(columns), "", { "aria-label": `No, leave ${brief(columns)} out` })));
  if (found.length <= 4) return found.map((f) => ask([f.column], f.evidence));
  return [ask(found.map((f) => f.column), `Such as ${found[0].column}: ${found[0].evidence}`)];
}

/** Asks about the inputs that a run relies on most. `some()` opens the list of what to leave out. */
export const reliesQuestion = (goal, columns, yes, some) => h("li", null, h("div", null, h("b", null, `This model relies most on ${brief(columns)}. Do you know ${columns.length > 1 ? "these" : "it"} before ${goal}?`), h("small", null, `Something that only comes together with ${goal}, or after it, makes scores look great now and fails later. Nobody can see that in the numbers.`)),
  h("div", { class: "tools" }, button(columns.length > 1 ? "Yes, all of them" : "Yes, I know it before", yes), button(columns.length > 1 ? "Not all…" : "No, leave it out…", some)));

/** What was answered with "Yes, I know it before", with the way back, or null. `change` gets the columns. */
export const vouched = (goal, columns, change) => (columns.length ? h("p", null, `You said that you know ${brief(columns)} before ${goal}. `, button("Change", () => change(columns), "text", { "aria-label": `Change the answer about ${brief(columns)}` })) : null);
/** The columns of a table of which somebody said that they are known before `goal`. */
const ONCE = " once"; // beside the columns with weights: each ID counts once
const knownFor = (app, name, goal) => (app.view.known_before[name]?.target === goal ? app.view.known_before[name].columns : []);

/**
 * Whether rows belong together, one question at a time, or that some are copies. `seen`: the answer of `related_rows`;
 * yes(column, use) and no(column) save an answer, change(columns) takes one back, clean() goes to the copies.
 */
function rowQuestions({ questions, independent, copies, beside, unsure }, { yes, no, change, clean }) {
  const [q] = questions, lines = [], tools = (...all) => h("div", { class: "tools" }, all);
  if (q) {
    const pick = q.choices?.length > 1 && select(q.choices, q.column, () => {}, { "aria-label": "Column that says which rows are later" });
    lines.push(h("li", { "data-does": "rows-answer", tabindex: -1 }, h("div", null, h("b", null, q.question), h("small", null, q.text)),
      tools(pick, button(q.use === "group" ? "Yes, keep them together" : "Yes, on later rows", () => yes(pick ? pick.value : q.column, q.use)), button(q.use === "group" ? "No, these rows are independent" : "No, the order does not matter", () => no(q.column)))));
  }
  if (copies) lines.push(h("li", null, h("div", null, h("b", null, `${plural(copies, "row")} ${copies === 1 ? (unsure ? "is the same as" : "is an exact copy of") : unsure ? "are the same as" : "are exact copies of"} another row${beside ? `, apart from ${brief(beside)}` : ""}`), h("small", null, unsure ? "If they are copies, a model may be tested on a row it has seen. If they are different things with the same values, leave them." : "A copy can end up on both sides, so that a model is tested on a row it has seen.")), tools(button("Look at them", clean))));
  if (independent.length) lines.push(h("li", null, h("p", null, `You said that the rows do not belong together by ${brief(independent)}. `, button("Change", () => change(independent), "text", { "aria-label": `Change the answer about ${brief(independent)}` }))));
  return lines;
}

/** What setting test rows aside does to blanks that were filled from rows a model may not know, or nothing. */
export function fillsNote(name, info, ahead = false) {
  const steps = info.fills_ahead, columns = [...new Set(steps.flatMap((s) => s.columns))], goal = targetOf(info), apart = [...new Set(steps.flatMap((s) => s.within ?? []))];
  if (!steps.length) return null;
  const inputs = columns.filter((c) => info.roles[c] !== "target" && info.roles[c] !== "event");
  return notice("warn", [`Blanks in ${brief(columns)} are filled ${ahead ? "from later rows, which a forecast cannot know" : "from all rows, so also from the test rows, and scores would look too good"}. “Set aside” undoes this fill in ${name}.`,
    ahead ? "Those values are blank again." : inputs.length > 0 && `Models then fill ${inputs.length === columns.length ? "these blanks" : brief(inputs)} with the same kind of value, learned from their training rows only${apart.length ? `, for all rows together and not for each ${brief(apart)}` : ""}.`,
    columns.includes(goal) && `Rows without ${goal} are not used.`].filter(Boolean).join(" "));
}
/** For a table that was made after such a fill, where it cannot be undone: say so, and lead to the table before it. */
function guessedNote(app, name, close) {
  const { tables } = app.view, columns = Object.keys(tables[name].guessed).filter((c) => tables[name].roles[c] !== "ignore");
  if (!columns.length) return "";
  let from = tables[name].source.copied?.table;
  while (tables[from] && Object.keys(tables[from].guessed).length) from = tables[from].source.copied?.table;
  return notice("warn", `Blanks in ${brief(columns)} were filled from all rows before ${name} was made, so also from its test rows. Scores can look too good.`, tables[from] && button(`Use ${from} instead`, () => {
    close();
    app.go("data", { table: from, choose: "target" });
  }));
}

/** `at`: "target", "inputs" or "rows", the step to begin with. */
export function targetDialog(app, name, at = "target") {
  const ahead = app.view.task === "forecasting", survival = app.view.task === "survival", box = h("div", { class: "form" });
  const leaving = h("div", { class: "row leaving" });
  const { box: frame, close } = dialog(`Choose what to predict from ${name}`, box, []);
  /** Say once what is not saved, for the button, for Escape and for a step back. Nothing is asked when nothing is lost. */
  frame.mayClose = (words) => {
    const what = pending();
    if (!what || leaving.children.length) return true;
    leaving.replaceChildren(h("p", null, `${what} not saved. ${words?.startsWith("Press Escape") ? "Press Escape" : "Close"} again to drop ${what.endsWith(" are") ? "them" : "it"}.`), ...(!keep ? [] : [button("Save and close", async () => {
      await (finish ?? keep)();
      close();
    })]));
    tell(leaving.firstChild.textContent);
    return false;
  };
  const leave = () => void (frame.mayClose() && close());
  const forgive = () => leaving.replaceChildren(); // it was changed again, or saved
  for (const kind of ["input", "change"]) box.addEventListener(kind, forgive);
  frame.classList.add("large");
  const steps = { target: ["What to predict", target], inputs: [ahead ? "Dates" : "Columns to learn from", ahead ? dates : inputs], rows: ["Test rows", rows] };
  const table = () => app.view.tables[name];
  let turn = 0, keep = null, finish = null, pending = () => ""; // `keep` saves what was chosen in the step that is shown, `finish` also what a step link would leave alone, `pending` says what that is

  function go(step) {
    const mine = ++turn, chosen = targetOf(table());
    keep = finish = null;
    pending = () => "";
    forgive();
    const body = h("div", { class: "form" });
    box.replaceChildren(h("ol", { class: "path" }, Object.entries(steps).map(([key, [words]], i) => h("li", { "aria-current": key === step ? "step" : null, tabindex: key === step ? -1 : null }, h("span", { class: "unseen" }, `Step ${i + 1} of 3: `), h("span", { class: "number", "aria-hidden": "true" }, String(i + 1)),
      key === step || (key !== "target" && !chosen) ? h("span", null, words) : button(words, async () => {
        await keep?.();
        go(key);
      }, "text")))), body);
    frame.scrollTop = 0;
    box.querySelector("[aria-current]").focus({ preventScroll: true });
    steps[step][1](body, () => mine === turn && frame.open).catch((error) => body.replaceChildren(problem(error)));
  }
  /** Save, then draw the page behind the dialog again, so that both show the same. */
  async function save(action, params) {
    await app.act(action, { table: name, ...params, revision: app.view.revision });
    await app.reload();
  }
  const roles = async (change) => Object.keys(change).length > 0 && save("roles", { roles: change });
  /** The button that goes on, with room for what went wrong. */
  function onward(words, act) {
    const said = h("div", { role: "alert" });
    const next = button(words, async () => {
      const free = busy(next);
      said.replaceChildren();
      try {
        await act();
      } catch (error) {
        said.replaceChildren(problem(error));
      } finally {
        free();
      }
    }, "main");
    return { next, node: (...more) => h("div", { class: "onward" }, leaving, h("div", { class: "row" }, next, button("Close", leave), more), said) };
  }
  const outdates = () => app.view.split?.table === name && !app.view.split.stale && h("small", null, "Test rows are already set aside. After a change here you have to set them aside again.") || "";

  // ---- 1: the column to predict

  async function target(body, here) {
    const info = table(), before = targetOf(info), columns = [...Object.keys(info.types), ...info.derived];
    const guess = h("div", { class: "form" }), picked = h("b"), scarce = h("p", { "aria-live": "polite", hidden: true }), { node: stage, say } = progress();
    const happened = Object.keys(info.roles).find((c) => info.roles[c] === "event"), event = select([["", "Choose a column"], ...columns], happened ?? "", () => show());
    let facts = new Map();
    // A count of visits in 3 days says something else than the same count in 30.
    const counted = app.view.counted_over[name], sizes = app.view.task === "regression" && columns.filter((c) => isType(info.types[c], "whole", "decimal") && c !== (counted?.count ?? before) && !(counted?.weight && info.roles[c] === "weight"));
    const over = sizes && select([["", "No, or every row covers the same"], ...sizes.map((c) => [c, `Yes, over ${c}`])], counted?.over ?? "", () => show(), { "data-does": "counted-over" });
    const store = async () => {
      const [chosen] = picker.chosen, unfit = facts.get(chosen)?.unfit_target;
      if (unfit) throw new Error(`${chosen} cannot be predicted here. ${unfit}`);
      if (survival && chosen && !event.value) throw new Error("Choose the column that says if it happened.");
      if (survival && chosen === event.value) throw new Error("Choose two different columns: one for the time and one for whether it happened.");
      await roles({ ...(chosen && chosen !== before ? { [chosen]: "target" } : {}), ...(survival && event.value !== (happened ?? "") ? { [event.value]: "event" } : {}) });
      const now = app.view.counted_over[name]?.over ?? "";
      if (over && over.value !== now) await save("count_over", { over: over.value || null });
    };
    keep = store;
    pending = () => (over && over.value !== (counted?.over ?? "") ? "What it is counted over is" : picker.chosen[0] && picker.chosen[0] !== before ? `${picker.chosen[0]} as the column to predict is` : survival && event.value !== (happened ?? "") ? "Your choice of the event is" : "");
    const { next, node } = onward("Next", async () => {
      await store();
      go("inputs");
    });
    const about = (c) => {
      const f = facts.get(c), type = typeWords(info.types[c] ?? "calculated");
      if (!f) return type;
      return f.unfit_target ? `not possible: ${f.unfit_target}` : [type, `${plural(f.unique, "different value")}${f.top && f.unique <= 4 ? ` (${f.top.map((t) => t.value).join(", ")})` : ""}`, f.missing > 0 && `${f.missing_pct.toFixed(1)}% blank`].filter(Boolean).join(", ");
    };
    const show = () => {
      const [chosen] = picker.chosen;
      picked.textContent = !chosen ? "Nothing chosen yet" : survival ? `Predict how long until ${event.value || "…"}, from ${chosen}` : over?.value && chosen !== counted?.target ? `Predict ${chosen} for one of ${over.value}` : `Predict ${chosen}`;
      next.disabled = !chosen || over?.value === chosen || (survival && !event.value);
      const f = app.view.task === "classification" && facts.get(chosen);
      const few = f && f.top && f.unique <= f.top.length ? rareWords(Object.fromEntries(f.top.map((t) => [t.value, t.count]))) : null;
      scarce.hidden = !few;
      scarce.textContent = few ? `${few} You can later say how many rows you can handle.` : "";
    };
    const picker = picking(survival ? "Column with the time" : "Column to predict", columns, before ? [before] : [], about, show, { one: true });
    body.replaceChildren(guessedNote(app, name, close), h("p", null, survival ? "Which column says how long each row was watched, until it happened or until nobody looked any more? And which one says if it had happened?" : ahead ? "Which number do you want to know in advance?" : "Which column holds the answer you want to know in advance, for rows where you do not have it yet?"),
      stage, guess, survival ? field("Column that says if it had happened", event, "Such as yes and no, or 1 and 0. Rows where it had not happened yet are not lost: they count until the end of their time.") : "", survival ? datesLink(app, name, async () => {
        await app.reload();
        go("target");
      }) : "", picker.node, over ? field("Is it a count or an amount over a time or a size?", over, "Such as visits over a number of days, or claims over an area. Models then learn the number for one day, and a row that covers more days counts more. If rows also have a weight of their own, both count. That column is no input.") : "",
      h("p", null, h("small", null, `This project predicts ${PURPOSE[app.view.task]}. `, h("a", { href: app.address("project") }, "Change that"), ` if you want to predict ${app.view.task === "classification" ? "an amount" : "something else"}.`)), node(picked), scarce, outdates());
    show();
    const seen = await factsOf(app, name, say);
    say("");
    if (!seen || !here()) return;
    facts = new Map(seen.columns.map((f) => [f.name, f]));
    picker.set(picker.chosen); // the same choice, now with what was found beside each name
    if (survival && !event.value) {
      event.value = likelyEvent(columns.filter((c) => c !== picker.chosen[0]), (c) => facts.get(c)?.unique >= 2 && facts.get(c).unique <= 5) ?? "";
      show();
    }
    const likely = seen.likely_targets.filter((l) => l.column !== before);
    if (!before && likely.length) guess.replaceChildren(h("ul", { class: "found" }, likely.map((l) => h("li", null, h("div", null, h("b", null, `Perhaps ${l.column}?`), h("small", null, `${l.why} Only a guess: ${about(l.column)}.`)), h("div", { class: "tools" }, button("Choose it", () => picker.set([l.column]), "", { "aria-label": `Choose it: predict ${l.column}` }))))));
  }

  // ---- 2: the columns to learn from

  async function inputs(body, here) {
    const info = table(), goal = targetOf(info), all = [...Object.keys(info.types), ...info.derived];
    const usable = all.filter((c) => c !== goal && !OTHER_JOBS[info.roles[c]]), jobs = all.filter((c) => OTHER_JOBS[info.roles[c]]), weighed = all.find((c) => info.roles[c] === "weight") ?? "";
    const { node: stage, say } = progress();
    body.replaceChildren(stage);
    let facts = new Map(), doubts = [], codes = [], leaks = [], known = knownFor(app, name, goal);
    const seen = await factsOf(app, name, say);
    // Whether a few IDs have most of the rows, so that a model would learn mostly from them.
    const spread = survival || ahead ? null : await app.act("rows_per_id", { table: name }).catch(() => null), counted = app.view.once[name] ? ONCE : weighed;
    if (!here()) return;
    say("");
    if (seen) {
      facts = new Map(seen.columns.map((f) => [f.name, f]));
      codes = seen.maybe_codes.filter((c) => info.types[c]);
      leaks = [...new Map([...seen.warnings, ...seen.answered ?? []].filter((w) => w.kind === "answer" && usable.includes(w.column)).map((w) => [w.column, w])).values()];
      doubts = Object.keys(DOUBTS).map((kind) => [kind, [...new Set(seen.warnings.filter((w) => w.kind === kind && usable.includes(w.column)).map((w) => w.column))]]).filter(([, columns]) => columns.length);
    }
    // The answers are looked up here, because what was measured is not measured again after one.
    if (leaks.length) doubts = [["answer", leaks.map((w) => w.column)], ...doubts.filter(([kind]) => kind !== "answer")];
    const doubt = new Map(doubts.toReversed().flatMap(([kind, columns]) => columns.map((c) => [c, DOUBTS[kind][0]])));
    // Only a number can say how many cases a row stands for. A file with a survey often says so in the name of the column.
    const counts = usable.filter((c) => !isType(info.types[c], "label", "text", "yes or no", "date", "moment")), hint = counts.find((c) => /(^|_)(weight|wt|wgt|pweight)$/i.test(c));
    const weight = !survival && select([["", "No, every row counts the same"], ...(spread ? [[ONCE, `Each ${spread.column} counts once`]] : []), ...[weighed, ...counts].filter(Boolean).map((c) => [c, `Yes, ${c} says how many`])], counted, () => show(), { "data-does": "weight" });
    const note = (c) => {
      const f = facts.get(c);
      return [known.includes(c) && doubt.get(c) === DOUBTS.answer[0] ? "" : doubt.get(c), LEFT_OUT[info.left_out[c]], isType(info.types[c], "text") && "free text", f?.missing > 0 && `${f.missing_pct.toFixed(0)}% blank`].filter(Boolean).join(", ");
    };
    const now = new Set(inputsOf(info)), count = h("b", null), found = h("ul", { class: "found" }), apart = h("ul", { class: "found" });
    const picker = picking("Columns to learn from", usable, usable.filter((c) => now.has(c)), note, () => show());
    const named = app.view.task === "classification" && !isType(info.types[goal], "yes or no") ? await outcomeNames(app, name) : null;
    if (!here()) return;
    const store = async () => {
      if (!picker.chosen.some((c) => c !== weight?.value)) throw new Error("Tick at least one column to learn from.");
      await roles(change());
      if (weight && (weight.value === ONCE) !== (counted === ONCE)) await save("count_once", { on: weight.value === ONCE });
      const names = named?.changed();
      if (names) await save("rename_outcomes", { names });
    };
    keep = store;
    pending = () => (Object.keys(change()).length || (weight && weight.value !== counted) ? "Your choice of columns is" : named?.changed() ? "The names of the outcomes are" : "");
    const { next, node } = onward("Next", async () => {
      await store();
      go("rows");
    });
    /** Only what differs, so that columns nobody touched stay automatic. */
    const change = () => {
      const chosen = new Set(picker.chosen);
      return { ...Object.fromEntries(usable.filter((c) => chosen.has(c) !== now.has(c)).map((c) => [c, !chosen.has(c) ? "ignore" : isType(info.types[c], "text") || info.left_out[c] ? "feature" : null])),
        ...(weight && weight.value !== counted ? { ...(weighed ? { [weighed]: "ignore" } : {}), ...(weight.value && weight.value !== ONCE ? { [weight.value]: "weight" } : {}) } : {}) };
    };
    const line = (text, why, tool) => h("li", null, h("div", null, h("b", null, text), h("small", null, why)), h("div", { class: "tools" }, tool));
    function show() {
      const chosen = new Set(picker.chosen.filter((c) => c !== weight?.value));
      count.textContent = `Learn from ${num(chosen.size)} of ${plural(usable.length, "column")}`;
      next.disabled = !chosen.size;
      const beside = usable.filter((c) => info.left_out[c] === "same rows" && !chosen.has(c)), asked = leaks.filter((w) => chosen.has(w.column) && !known.includes(w.column));
      const answer = async (columns, yes) => {
        await save("known_before", { columns, known: yes });
        known = knownFor(app, name, goal);
        picker.set(picker.chosen);
      }, said = vouched(goal, known.filter((c) => chosen.has(c)), (columns) => answer(columns, false));
      const without = (columns) => picker.set(picker.chosen.filter((c) => !columns.includes(c)));
      const left = doubts.filter(([kind]) => kind !== "answer").map(([kind, columns]) => [kind, columns.filter((c) => chosen.has(c))]).filter(([, columns]) => columns.length);
      found.replaceChildren(...leakQuestions(goal, asked, (columns) => answer(columns, true), without), ...(said ? [h("li", null, said)] : []), ...(beside.length ? [line(`${brief(beside)}: not ticked`, `Worked out from the same rows as ${goal}. For a new row you will have neither.`)] : []), ...left.map(([kind, columns]) => line(`${brief(columns)}: ${DOUBTS[kind][0]}`, DOUBTS[kind][1], button(columns.length > 1 ? `Leave these ${columns.length} out` : "Leave it out", () => without(columns), "", { "aria-label": `Leave out ${brief(columns)}` }))),
        ...(spread?.uneven && !weight.value ? [line(`A few values of ${spread.column} have most of the rows: up to ${num(spread.most)}, where ${num(spread.usual)} is usual`, `A model then learns mostly from those few. Or let each of the ${num(spread.ids)} count once, however many rows it has.`, button("Count each once", () => {
          weight.value = ONCE;
          show();
        }))] : []),
        ...(codes.length ? [line(`${plural(codes.length, "column")} may hold codes: ${brief(codes)}`, "Whole numbers with few different values. A model reads them as amounts, so 3 is more than 2. That is wrong when 1, 2 and 3 stand for names.", button("Choose which are codes…", () => labels(body, codes, facts, async () => roles(change()))))] : []));
      found.hidden = !found.children.length;
    }
    body.replaceChildren(h("p", null, "A model learns ", h("b", null, survival ? `how long until ${jobs.find((c) => info.roles[c] === "event") ?? "it happens"}` : goal), " from the columns you tick. Keep those you will also have for new rows."), named?.node ?? "", found, apart, picker.node,
      ...(weight ? [field("Does each row stand for a different number of people or cases?", weight, `Such as a survey weight. Models and scores then count the rows by it, and it is no input.${spread ? "" : " To let each ID count once, give the column with the IDs the use Group first."}${hint && !weighed ? ` ${hint} may be one.` : ""} A column for how important a row is does not fit here.`)] : []),
      ...(jobs.length ? [h("small", null, `Not in the list: ${jobs.map((c) => `${c} (${OTHER_JOBS[info.roles[c]]})`).join(", ")}.`)] : []), node(count), outdates());
    show();
    tell(count.textContent); // it took a moment
    const { node: looking, say: told } = progress();
    apart.append(h("li", null, looking));
    const related = await app.run("related_rows", { table: name }, "Rows that belong together", { always: true, say: told }).catch(() => null);
    if (!here()) return;
    const draw = () => {
      apart.replaceChildren(...(related ? rowQuestions(related, {
        yes: async (column, use) => {
          await store();
          await save("roles", { roles: { [column]: use } });
          go("inputs");
        },
        no: async (column) => {
          await save("independent", { columns: [column] });
          Object.assign(related, { questions: related.questions.slice(1), independent: [...related.independent, column] });
          draw();
        },
        change: async (columns) => {
          await store();
          await save("independent", { columns, independent: false });
          go("inputs");
        },
        clean: () => {
          close();
          location.hash = app.address("data", { table: name, view: "clean", show: "found" });
        },
      }) : []));
      apart.hidden = !apart.children.length;
    };
    draw();
  }

  /** Tick the number columns that are really names, and turn them into categories in one go. */
  async function labels(body, codes, facts, first) {
    const about = (c) => {
      const f = facts.get(c);
      return `${f.unique} different values, ${num(f.min)} to ${num(f.max)}`;
    };
    keep = first; // a step link leaves the codes alone, but not the ticks of the step before
    const before = pending;
    pending = () => (picker.chosen.length ? "Your choice of codes is" : before());
    const count = h("span"), picker = picking("Columns with codes", codes, [], about, () => show());
    const treat = async () => {
      const types = Object.fromEntries(picker.chosen.map((c) => [c, "category"]));
      await first(); // the columns ticked in the step before
      if (picker.chosen.length) await save("types", { types });
      return types;
    };
    finish = treat;
    const { next, node } = onward("Treat as codes", async () => {
      const types = await treat();
      toast(`Saved. ${plural(Object.keys(types).length, "column")} now ${Object.keys(types).length === 1 ? "holds" : "hold"} codes.`);
      go("inputs");
    });
    const show = () => {
      count.textContent = `${picker.chosen.length} chosen`;
      next.disabled = !picker.chosen.length;
    };
    body.replaceChildren(h("p", null, "Tick the columns whose numbers stand for names, such as 1 = north, 2 = east, 3 = south."), h("p", null, h("small", null, "Leave out counts, such as the number of children, and scales where more means more, such as age groups or the stage of a disease.")),
      picker.node, node(count, button("Back", async () => {
        await first();
        go("inputs");
      }, "text")));
    show();
  }

  // ---- 2, for a forecast: when each row happened

  async function dates(body) {
    const info = table(), goal = targetOf(info), by = Object.fromEntries(Object.entries(info.roles).map(([c, r]) => [r, c]));
    const all = [...Object.keys(info.types), ...info.derived].filter((c) => c !== goal), made = madeDates(info), dated = [...made, ...all.filter((c) => isType(info.types[c], "date", "moment"))];
    const usual = made.length ? made : dated; // a date that somebody made was made for this
    const pair = !made.length && !all.some((c) => isType(info.types[c], "moment")) && dayAndClock(all.map((c) => ({ name: c, type: info.types[c] })));
    const time = select([["", "Choose a column"], ...dated, ...all.filter((c) => !dated.includes(c))], by.time ?? (usual.length === 1 ? usual[0] : ""), () => show());
    const series = chain("Column that names the series", all, by.group ? [by.group] : [], { none: "The table is one series", then: "Together with", hint: "Such as the shop, when every shop gets its own forecast. Choose the product as well when every product of a shop gets one." });
    const whenKnown = (c) => (WHEN.some(([k]) => k && k === info.roles[c]) ? info.roles[c] : "");
    const others = all.filter((c) => !OTHER_JOBS[info.roles[c]] || info.roles[c] === "group" || info.roles[c] === "time").filter((c) => info.roles[c] !== "ignore" && !isType(info.types[c], "date", "moment") && !info.left_out[c]);
    const when = new Map(others.map((c) => [c, select(WHEN, whenKnown(c), undefined, { "aria-label": `When you know ${c}` })])), known = h("div", { class: "form" });
    /** Several columns name a series together through a new column, which a model also makes in new rows. */
    const named = () => series.chosen.join(", "), together = () => series.chosen.length > 1 && !all.includes(named());
    const change = () => ({
      ...Object.fromEntries([...when].filter(([c, box]) => box.value !== whenKnown(c) && c !== time.value && !series.chosen.includes(c)).map(([c, box]) => [c, box.value || null])),
      ...(time.value && time.value !== by.time ? { [time.value]: "time" } : {}),
      ...(named() !== (by.group ?? "") ? { [named() || by.group]: named() ? "group" : null } : {}),
    });
    const store = async () => {
      if (!time.value) return;
      if (series.chosen.includes(time.value)) throw new Error("The date and the series cannot be the same column.");
      if (together()) await save("steps", { steps: [...info.steps, { op: "derive", name: named(), formula: `concat(${series.chosen.map((c) => formulaName(app, c)).join(', " / ", ')})` }] });
      await roles(change());
    };
    keep = store;
    pending = () => (time.value && Object.keys(change()).length ? "Your choice of dates is" : "");
    const { next, node } = onward("Next", async () => {
      await store();
      go("rows");
    });
    const show = () => {
      next.disabled = !time.value;
      const rest = others.filter((c) => c !== time.value && !series.chosen.includes(c));
      known.hidden = !rest.length;
      known.replaceChildren(h("h3", null, "When do you know these columns?"), list([{ key: "column", label: "Column", head: true }, { key: "when", label: "You know it", render: (r) => when.get(r.column) }], rest.map((column) => ({ column })), { label: "When the other columns are known" }),
        h("small", null, "In advance: a planned promotion or a price, also for the days to forecast. Only afterwards: the weather, or the prices of others. Smoothing uses none of them, ridge and boosted trees use all."));
    };
    body.replaceChildren(h("p", null, "A forecast of ", h("b", null, goal), " learns from its own past, the calendar, and the columns you know."), pair && h("div", { class: "notice beside" }, h("p", null, `${pair.day} has the date and ${pair.clock} the time of day. For a forecast by the hour, both belong in one column.`), h("div", { class: "row" }, button("Make one column of both", async () => {
      await save("steps", { steps: [...info.steps, asOneMoment(app, pair)] });
      await dates(body);
    }))), field("Column with the date", time), series.node, known, node(), outdates());
    show();
  }

  // ---- 3: the test rows

  async function rows(body, here) {
    const now = app.view.split?.table === name && !app.view.split.stale ? app.view.split : null;
    const aside = splitForm(app, name, table(), async () => {
      const next = thenNext(".go");
      close();
      toast("The test rows are set aside. Next: train a model.", false, app.address("model"));
      await app.reload();
      next();
    }), found = h("div"), look = async (say) => {
      await lookThrough(app, name, say);
      if (here() && cleanFirst(app, name)) found.replaceChildren(notice("warn", `${foundWords(app, name)} Clean first: after a change you have to set test rows aside again.`, button("Look at them", () => {
        close();
        location.hash = cleanFirst(app, name)?.[1] ?? app.address("data", { table: name, view: "clean" });
      })));
    };
    const filled = () => JSON.stringify([...aside.querySelectorAll("input, select")].map((n) => (n.type === "checkbox" ? n.checked : n.value))), start = filled();
    pending = () => (filled() === start ? "" : "Your settings for the test rows are");
    aside.querySelector(".go").prepend(leaving); // in sight, with the button that asked
    aside.querySelector(".go").append(button("Close", leave));
    aside.querySelector(".go").classList.add("onward");
    if (table().rows <= QUICK || foundWords(app, name)) look().catch(() => {}); // the page for cleaning says what went wrong
    else {
      const { node, say } = progress();
      found.append(button("Look for problems before you go on", () => look(say), "text"), node);
    }
    body.replaceChildren(found, h("p", null, ahead ? "The last periods are locked away. At the end you forecast them once and see how good the model really is." : "Some rows are locked away. At the end you predict them once and see how good the model really is, on rows it has never seen."),
      now && h("p", null, `Now ${num(now.rows.test)} rows are set aside. Setting rows aside again makes a new choice.`) || "",
      aside);
  }
  go(at !== "target" && targetOf(table()) ? at : "target");
}

/**
 * The outcomes of the target, to rename, join or treat as unknown. `changed()`: the whole list of old and new names,
 * or null when it is as it was saved. Null instead of all this where a project has no such names, or far too many.
 */
async function outcomeNames(app, name) {
  const seen = await app.act("look_at_outcomes", { table: name }).catch(() => null);
  if (!seen || seen.different < 2 || seen.different > 300) return null;
  const now = new Map(seen.outcomes.map((o) => [o.name, o.becomes])), rows = new Map(seen.outcomes.map((o) => [o.name, o.rows]));
  const list = h("div", { class: "form" }), asked = h("ul", { class: "found" }), sum = h("small", { "aria-live": "polite" }), boxes = new Map(), kept = new Set();
  const names = () => Object.fromEntries([...now].filter(([old, to]) => to !== old).map(([old, to]) => [old, to || null]));
  const start = JSON.stringify(names());
  const say = () => {
    const after = new Set([...now.values()].filter(Boolean)), unknown = [...now].filter(([, to]) => !to).reduce((n, [old]) => n + rows.get(old), 0);
    sum.textContent = `Models learn ${plural(after.size, "outcome")}.${unknown ? ` ${plural(unknown, "row")} with an unknown outcome are not used.` : ""}${after.size < 2 ? " At least two must stay." : ""}`;
    const open = seen.alike.filter((a) => !kept.has(a.from) && now.get(a.from) === a.from);
    asked.replaceChildren(...open.slice(0, 5).map((a) => h("li", null, h("div", null, h("b", null, `${a.from} (${num(a.rows)}) ${a.kind === "the same" ? "looks like" : "may be a typing error of"} ${a.to} (${num(a.to_rows)}). Join them?`)),
      h("div", { class: "tools" }, button("Join", () => set(a.from, a.to), "", { "aria-label": `Join ${a.from} with ${a.to}` }), button("Keep apart", () => {
        kept.add(a.from);
        say();
      }, "text", { "aria-label": `Keep ${a.from} apart from ${a.to}` })))),
    ...(open.length > 5 ? [h("li", null, h("small", null, `${open.length - 5} more after these.`))] : []));
    asked.hidden = !open.length;
  };
  const set = (old, to) => {
    now.set(old, to);
    boxes.get(old).value = to;
    say();
    list.dispatchEvent(new Event("input", { bubbles: true })); // the dialog asks before it forgets this
  };
  for (const { name: old, rows: count, becomes } of seen.outcomes) {
    const box = input(becomes, { maxlength: 200, placeholder: "Unknown" });
    box.addEventListener("input", () => {
      now.set(old, box.value.trim());
      say();
    });
    boxes.set(old, box);
    list.append(field(`${old} (${plural(count, "row")})`, box));
  }
  say();
  const node = h("div", { class: "form" }, asked, fold(`Names of the ${num(seen.different)} outcomes`, h("small", null, "Give two the same name to join them. Leave a name empty when the outcome is unknown: its rows are then not used. The table itself stays as it is."), list, sum));
  return { node, changed: () => (JSON.stringify(names()) === start ? null : names()) };
}

/** The shared picker, which can also be told what to choose. A new choice keeps what was searched for. */
function picking(legend, columns, chosen, note, onchange, more = {}) {
  const node = h("div");
  let list;
  const set = (names) => {
    const old = list?.querySelector("input[type=search]"), wanted = old?.value, typing = old && old === document.activeElement;
    list = columnPicker(legend, columns, names, { ...more, notes: Object.fromEntries(columns.map((c) => [c, note(c)])) });
    list.addEventListener("change", onchange);
    node.replaceChildren(list);
    const search = list.querySelector("input[type=search]");
    if (wanted) {
      search.value = wanted;
      search.dispatchEvent(new Event("input"));
    }
    if (typing) search.focus();
  };
  set(chosen);
  return { node, get chosen() { return list.chosen; }, set(names) {
    const changed = [...names].sort().join("\n") !== [...list.chosen].sort().join("\n");
    set(names);
    if (changed) node.dispatchEvent(new Event("input", { bubbles: true })); // the dialog asks before it forgets this
    onchange();
  } };
}
