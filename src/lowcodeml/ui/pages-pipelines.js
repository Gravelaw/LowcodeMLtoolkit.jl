// Pipelines, on the Data page: all that leads to a finished table, how its last run went, and running it again.
import { blob, button, closer, copyText, dialog, empty, field, fold, form, h, input, list, more, notice, num, plural, post, s, save, section, select, table, tick, checkbox, toast, url, when } from "./core.js";
import { asking } from "./pages-connect.js";
import { testRowsQuestion } from "./test-rows.js";

const act = (app, name, params = {}) => post(`projects/${url(app.id)}/actions/${name}`, params);
export const address = (app, name) => app.address("data", { view: "pipelines", name });

// ---- how it stands

/** "today 06:04", or the date when that is longer ago. */
export function ago(iso) {
  const then = new Date(iso), now = new Date(), clock = then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const days = Math.round((new Date(now).setHours(0, 0, 0, 0) - new Date(then).setHours(0, 0, 0, 0)) / 864e5);
  return days === 0 ? `today ${clock}` : days === 1 ? `yesterday ${clock}` : when(iso);
}
/** One word, its colour, and when. */
function state(p) {
  if (p.running) return ["running", "", `since ${ago(p.running.started)}`];
  const failed = p.last && ["stopped", "failed", "cut off"].includes(p.last.result);
  const same = p.last_good && ago(p.last_good) === ago(p.last?.started), from = !p.last_good ? "" : same ? "Tables are from the run before" : `Tables from ${ago(p.last_good)}`;
  if (failed) return ["stopped", "bad", [ago(p.last.started), from].filter(Boolean).join(". ")];
  if (p.waits) return ["out of use", "", "An earlier version is in use"];
  if (p.late) return ["late", "warn", p.last_good ? `Last good run ${ago(p.last_good)}` : "It did not run yet"];
  if (p.question.length) return ["up to date, with a question", "warn", ago(p.last_good)];
  return p.last_good ? ["up to date", "", ago(p.last_good)] : ["not run yet", "", ""];
}
export function stateLine(p) {
  const [word, kind, time] = state(p);
  return h("p", { class: "state-line", title: p.last ? when(p.last.started) : null }, h("b", { class: kind }, `${word[0].toUpperCase()}${word.slice(1)}`), time && h("small", null, time));
}

// ---- the page

export async function pipelinesPage(app) {
  const { pipelines } = await act(app, "pipelines"), back = h("a", { href: app.address("data") }, "Back to the tables");
  if (!pipelines.length) return { title: "Pipelines", actions: back, body: empty("No pipeline yet", h("p", null, "A pipeline reads files and folders and copies tables of a database again, makes everything behind a finished table again, and replaces all of it at once. Open the finished table, and choose “Keep this table up to date…” in its first step.")) };
  const one = pipelines.find((p) => p.name === app.query.name) ?? (pipelines.length === 1 ? pipelines[0] : null);
  if (!one) {
    const trouble = (p) => ["bad", "warn", ""].indexOf(state(p)[1]);
    return { title: "Pipelines", about: "What keeps finished tables up to date. Those with trouble come first.", actions: back, body: h("section", null, table([
      { key: "name", label: "Pipeline", head: true, render: (p) => h("a", { href: address(app, p.name) }, p.name) }, { key: "table", label: "Finished table" },
      { key: "state", label: "How it stands", sort: trouble, render: stateLine },
    ], pipelines.sort((a, b) => trouble(a) - trouble(b)), { label: "Pipelines" })) };
  }
  const { runs } = await act(app, "pipeline_history", { name: one.name });
  const update = button(one.stopped ? "Update again" : "Update", () => refresh(app, one), "main", { disabled: Boolean(one.running) });
  const says = h("p");
  standing(app, one).then((words) => says.replaceChildren(words), () => says.remove()); // the system may take a second
  return {
    title: one.name,
    about: stateLine(one),
    actions: [pipelines.length > 1 && h("a", { href: app.address("data", { view: "pipelines" }) }, "All pipelines"), update, more(button("Update by itself…", () => byItself(app, one)), button("Settings…", () => settings(app, one)), Object.keys(one.changed_only).length > 0 && button("Copy everything now", () => refresh(app, one, { everything: true })), one.versions.length > 1 && button("Use an earlier version…", () => goBack(app, one)), button("Remove pipeline…", () => remove(app, one)))].filter(Boolean),
    body: [...one.question.map((q) => testRowsQuestion(app, q)), ...[trouble(app, one, runs)].flat(), one.broken ? notice("bad", one.broken) : h("section", null, h("h2", null, "How the table is made"), picture(app, one), h("h3", null, "As text"), h("ol", null, one.steps.map((t) => h("li", null, t))), says, one.answers?.file && h("p", null, `Answers of ${one.answers.model}: `, button(`Download ${one.answers.file}`, async () => save(await blob(`${app.home()}/exports/${url(one.answers.file)}`), one.answers.file), "text"))), past(one, runs)].filter(Boolean),
  };
}

/** What went wrong and what can be done about it, above everything else. */
function trouble(app, p, runs) {
  if (p.stopped) {
    const { unmet, looked } = p.stopped, seen = h("section", { hidden: true });
    const lines = unmet.map((u) => h("li", null, h("b", null, u.rule), ` in ${u.table}: ${u.says}`, u.rows > 0 && [" ", button("Show these rows", async () => {
      const found = await act(app, "pipeline_rows", { name: p.name, table: u.table, number: u.number });
      seen.hidden = false;
      seen.replaceChildren(h("p", null, `${plural(found.rows, "row")} of ${u.table} ${found.rows === 1 ? "breaks" : "break"} “${found.rule}”.${found.rows > found.examples.length ? ` The first ${found.examples.length}:` : ""}`),
        table([{ key: "row", label: "Row", num: true, render: (e) => num(e.row) }, ...found.columns.map((c) => ({ key: c, render: (e) => (e.values[c] == null ? h("i", null, "blank") : String(e.values[c])) }))], found.examples, { label: "Rows that break the rule" }));
    }, "text", { "aria-label": `Show the rows of ${u.table} that break: ${u.rule}` })]));
    const early = unmet.some((u) => u.number === undefined) && h("p", null, "Perhaps the source was still being filled when it was copied.");
    const ruled = unmet.find((u) => u.number !== undefined);
    return [notice("bad", `${unmet.length} of ${looked} rules ${unmet.length === 1 ? "is" : "are"} not met, so nothing was replaced.`, h("ul", null, lines), early,
      h("div", { class: "row" }, ruled && h("a", { href: app.address("data", { table: ruled.table, view: "clean", show: "rules" }) }, "Change the rules"), button("Use these rows anyway…", () => anyway(app, p)))), seen];
  }
  const last = runs[0];
  if (!p.running && last && ["failed", "cut off"].includes(last.result)) return notice("bad", last.error, last.result === "failed" && h("p", null, "Every table stayed as it was."));
  const slow = Object.entries(last?.copied ?? {}).filter(([t, c]) => c.way === "all" && c.seconds > SLOW && !p.changed_only[t]);
  if (slow.length) return notice("info", `Copying ${slow.map(([t, c]) => `${t} took ${Math.round(c.seconds / 60)} minutes`).join(", and ")}. Much of it may not have changed.`, button("Copy only what changed…", () => settings(app, p)));
  if (p.waits) return notice("warn", "You went back to an earlier version. A schedule changes nothing until you press Update.");
  const news = last?.news ?? [], warned = last?.warnings ?? [];
  if (news.length || warned.length) return notice("warn", "The last run found something to look at.", list([...news, ...warned.map((w) => `${w.rule} in ${w.table}: ${w.says}`)]));
  return null;
}

const WAYS = { remote: ["Copied from", (b) => b.source], watched: ["Read again from", (b) => b.source], file: ["Stays as it is", (b) => b.source], combine: ["Combined", null], groups: ["Summarized", null], reshape: ["Reshaped", null], sql: ["Made with SQL", null], live: ["Made with SQL, which asks", (b) => b.connection], copy: ["Copied", null] };
/** The tables as boxes from left to right, on a phone below each other. The list of steps says the same in words. */
function picture(app, { boxes, table: end }) {
  const depth = {};
  for (const b of boxes) depth[b.table] = Math.max(-1, ...b.from.map((f) => depth[f] ?? -1)) + 1;
  const lines = s("svg", { "aria-hidden": "true" }), last = Math.max(...Object.values(depth)), nodes = {};
  const lanes = Array.from({ length: last + 1 }, (_, at) => h("div", { class: "lane" }, boxes.filter((b) => depth[b.table] === at).map((b) => {
    const [words, of] = WAYS[b.way] ?? ["Made", null], more_ = [b.rows != null && plural(b.rows, "row"), b.fixes > 0 && `${b.fixes} ${b.fixes === 1 ? "fix" : "fixes"}`, b.rules > 0 && plural(b.rules, "rule")].filter(Boolean).join(", ");
    return (nodes[b.table] = h("a", { class: `made-box ${b.table === end ? "end" : ""}`, href: app.address("data", { table: b.table }) }, h("small", null, of ? `${words} ${of(b)}` : words), h("b", null, b.table), h("small", null, more_)));
  })));
  const board = h("div", { class: "made-board" }, lines, lanes);
  new ResizeObserver(() => {
    const all = board.getBoundingClientRect(), down = getComputedStyle(board).flexDirection === "column";
    lines.setAttribute("viewBox", `0 0 ${all.width} ${all.height}`);
    lines.replaceChildren(...boxes.flatMap((b) => b.from.filter((f) => nodes[f]).map((f) => {
      const a = nodes[f].getBoundingClientRect(), z = nodes[b.table].getBoundingClientRect();
      const [x1, y1, x2, y2] = down ? [a.left, a.top + a.height / 2, z.left, z.top + z.height / 2] : [a.right, a.top + a.height / 2, z.left, z.top + z.height / 2];
      const [p, q, r, t] = [x1 - all.left, y1 - all.top, x2 - all.left, y2 - all.top], mx = (p + r) / 2;
      return s("path", { d: down ? `M${p} ${q}H2V${t}H${r}` : `M${p} ${q}C${mx} ${q} ${mx} ${t} ${r} ${t}` });
    })));
  }).observe(board);
  return board;
}

const SLOW = 300; // seconds after which copying only what changed is proposed
const RESULT = { done: "Updated", "nothing new": "Nothing new", stopped: "Stopped", failed: "Failed", "cut off": "Cut off", back: "Earlier version", waits: "Waited" };
const WHO = { user: "you", schedule: "the schedule", assistant: "an assistant" };
function past(p, runs) {
  if (!runs.length) return null;
  const rows = (r) => (r.rows?.[p.table] ? `${num(r.rows[p.table][1])}, before ${num(r.rows[p.table][0])}` : "");
  const long = (r) => (r.seconds == null ? "" : r.seconds < 90 ? `${Math.max(1, Math.round(r.seconds))} s` : `${Math.round(r.seconds / 60)} min`);
  const moved = (r) => h("div", null, Object.entries(r.copied ?? {}).map(([t, c]) => h("div", null, c.said ?? `${t}: ${c.added == null ? "" : `${num(c.added)} new, ${num(c.changed)} changed, ${num(c.removed)} gone. `}Read ${plural(c.read, "row")}${c.way === "changed" ? ", only what changed" : ""}`)));
  const said = (r) => [r.error, r.reason && `Used anyway: ${r.reason}`, r.tries && `Tried ${r.tries.length + 1} times.`].filter(Boolean).join(" ");
  return section("Runs", null, table([
    { key: "started", label: "When", render: (r) => h("span", { title: when(r.started) }, ago(r.started)) }, { key: "result", label: "Result", render: (r) => `${RESULT[r.result] ?? r.result}${r.question ? ", with a question" : ""}` },
    { key: "who", label: "Started by", render: (r) => WHO[r.who] ?? r.who }, { key: "rows", label: `Rows of ${p.table}`, sort: false, render: rows },
    runs.some((r) => r.copied) && { key: "copied", label: "Copied", wrap: true, sort: false, render: moved },
    { key: "seconds", label: "Took", num: true, render: long },
  ], runs, { label: "Runs", more: (r) => said(r) || null }));
}

// ---- what can be done

async function refresh(app, p, more_ = {}) {
  const result = await asking(app, "refresh_pipeline", { name: p.name, ...more_ }, `Update ${p.name}`);
  if (result === null) return app.reload(); // it says on the page what stopped it
  if (!result) return undefined;
  toast(result.says);
  return app.reload();
}

function anyway(app, p) {
  const why = input("", { required: true, maxLength: 500 });
  const { box } = dialog("Use these rows anyway?", form("Use these rows", async () => {
    box.close();
    await refresh(app, p, { anyway: why.value });
  }, h("p", null, `The rows of ${ago(p.stopped.time)} break these rules:`), list(p.stopped.unmet.map((u) => `${u.rule} in ${u.table}: ${u.says}`)), field("Why can they be used?", why, "It is kept with the run.")), [closer("Cancel")]);
}

const AGES = [["", "Never"], ["1 day", "Older than a day"], ["1 week", "Older than a week"], ["1 hour", "Older than an hour"]];
const ages = (now) => (now && !AGES.some(([a]) => a === now) ? [...AGES, [now, `Older than ${now}`]] : AGES);

async function settings(app, p) {
  const found = await act(app, "pipeline_choices", { name: p.name });
  const keep = input(p.keep, { type: "number", min: 1, max: 1000 }), least = input(p.least, { type: "number", min: 0, max: 100 }), expected = select(ages(p.expected), p.expected ?? "");
  const settle = p.boxes.some((b) => b.way === "watched") && input(p.settle, { type: "number", min: 0, max: 3600 });
  const models = [["", "No model"], ...found.models.map((m) => [m, m])];
  if (p.answers && !found.models.includes(p.answers.model)) models.push([p.answers.model, p.answers.model]);
  const answers = select(models, p.answers?.model ?? "");
  const sources = found.sources.map((one) => rowsOf(one, p.changed_only[one.table]));
  const { box } = dialog(`Settings of ${p.name}`, form("Save", async () => {
    await app.run("save_pipeline", { name: p.name, keep: Number(keep.value), least: Number(least.value), expected: expected.value, ...(settle && { settle: Number(settle.value) }), answers: answers.value, changed_only: Object.fromEntries(sources.map((one) => [one.table, one.value()])) }, `Settings of ${p.name}`, { always: true });
    box.close();
    app.reload();
  }, field("Versions to keep", keep, "Older ones are deleted, except rows that a model or a split still uses."), field("Stop when fewer rows come than this percentage of last time", least, "0 takes this check away."), field("Say that it is late when the last good run is", expected),
  settle && field("Seconds a file has to rest before it is read", settle, "Until then it counts as still being written. Choose more for a program that writes with long pauses."),
  sources.map((one) => one.node),
  found.models.length > 0 && field(`Model that answers for ${p.table} after each run`, answers, "Its version in production is used. The answers go to a file that you can download here.")), [closer("Cancel")]);
}

/** Everything of a source, or only what changed. */
function rowsOf(one, now) {
  const time = select([["", "Copy everything each time"], ...one.times.map((c) => [c, `Copy only what changed, by ${c}`])], now?.changed ?? "", () => show());
  const id = input((now ? now.id : one.id).join(", ")), back = input(now?.back ?? "", { type: "number", min: 0, max: 3650, placeholder: "1" }), full = input(now?.full ?? 7, { type: "number", min: 1, max: 3650 });
  const more_ = h("div", { class: "form" }, field("Columns that name a row", id, "Rows that came late, changed or were deleted are found by them. If no column does, copy everything each time."), field("Days to look back", back), field("Copy everything again after so many days", full), h("p", null, "A value that changes while its time stays the same is only found when everything is copied again. So is a row from before the days to look back that gets another old time."));
  const show = () => {
    more_.hidden = !time.value;
    id.required = Boolean(time.value);
  };
  show();
  const value = () => (time.value ? { changed: time.value, id: id.value.split(",").map((c) => c.trim()).filter(Boolean), back: back.value === "" ? null : Number(back.value), full: full.value === "" ? null : Number(full.value) } : null);
  return { table: one.table, value, node: h("fieldset", { class: "form" }, h("legend", null, h("h3", null, `Rows of ${one.table}`)), one.times.length ? field("What is copied", time) : h("p", null, "Everything is copied each time, because no column has dates or times."), more_) };
}

/** Whether this computer has a schedule for the pipeline, and when it last ran. */
async function standing(app, p) {
  const { says, last } = await act(app, "pipeline_standing", { name: p.name });
  return `${says}${last ? ` It last ran ${ago(last.started)}${["done", "nothing new"].includes(last.result) ? "" : `: ${(RESULT[last.result] ?? last.result).toLowerCase()}`}.` : ""}`;
}

/** "Update by itself…": the finished text for the scheduler of this computer. Only the user can hand it over. */
async function byItself(app, p) {
  const at = input("09:00", { type: "time", required: true }), body = h("div", { class: "form" }), there = h("p", { role: "status" });
  const look = async () => there.replaceChildren(await standing(app, p), " ", button("Check again", look, "text"));
  let system = null;
  const draw = async () => {
    if (!at.value) return;
    const found = await act(app, "pipeline_schedule", { name: p.name, at: at.value.slice(0, 5), system });
    system = found.system;
    const text = h("pre", { tabindex: 0, "aria-label": "Text for the schedule" }, found.text);
    body.replaceChildren(h("p", null, found.how), h("div", { class: "row" }, button("Copy", () => copyText(found.text), "main")), text, h("h3", null, "What this needs"), list(found.needs),
      fold("Take it away again", h("p", null, "Paste this in the same place:"), h("pre", { tabindex: 0, "aria-label": "Text that takes the schedule away" }, found.off)),
      fold("Another system", field("Scheduler", select(Object.entries(found.systems), system, (to) => { system = to; return draw(); }))));
  };
  at.addEventListener("change", draw);
  await draw();
  look();
  dialog(`Update ${p.name} by itself`, h("div", { class: "form" }, h("p", null, "Your computer starts the run every day, also when this page is closed. Choose a time when it is on, such as one when you are at work."), there, field("Every day at", at), body));
}

function goBack(app, p) {
  const which = select(p.versions.filter((v) => !v.in_use).map((v) => [String(v.version), `${ago(v.time)}${v.rows == null ? "" : `, ${plural(v.rows, "row")}`}`]), "");
  const { box } = dialog("Use an earlier version", form("Use this version", async () => {
    await act(app, "pipeline_back", { name: p.name, version: Number(which.value) });
    box.close();
    toast(`${p.table} has the rows of that version again.`);
    app.reload();
  }, field("Version of", which), h("p", null, "All tables of the pipeline go back, with the fixes they had then. A schedule changes nothing until you press Update.")), [closer("Cancel")]);
}

function remove(app, p) {
  const { box } = dialog(`Remove the pipeline ${p.name}?`, form("Remove pipeline", async () => {
    await act(app, "remove_pipeline", { name: p.name });
    box.close();
    await app.go("data", { table: p.table });
  }, h("p", null, "Its tables stay as they are now. Its earlier versions and its history are deleted.")), [closer("Cancel")]);
  box.querySelector(".go > .main").classList.add("delete");
}

/** "Keep this table up to date…": what a run would do, before anything is kept. */
export async function keepUpdated(app, name) {
  const plan = await app.run("pipeline_proposal", { table: name }, `Look at what leads to ${name}`, { always: true });
  if (!plan) return;
  const steps = h("ol", null, plan.steps.map((t) => h("li", null, t)));
  if (plan.stops.length) return void dialog("This table can't be kept up to date yet", h("div", null, list(plan.stops), fold("What leads to it", steps)));
  const called = input(plan.name, { required: true, maxLength: 64 }), expected = select(AGES, "");
  const ids = Object.entries(plan.once).map(([t, columns]) => ({ t, columns, box: checkbox(true) }));
  const { box } = dialog(`Keep ${name} up to date`, form("Make pipeline", async () => {
    await app.run("save_pipeline", { name: called.value.trim(), table: name, expected: expected.value, once: Object.fromEntries(ids.filter((i) => i.box.checked).map((i) => [i.t, i.columns])) }, `Pipeline for ${name}`, { always: true });
    box.close();
    await app.go("data", { view: "pipelines", name: called.value.trim() });
  }, h("p", null, "Each run does this:"), steps, field("Name of the pipeline", called), field("Say that it is late when the last good run is", expected),
  ids.length > 0 && h("fieldset", null, h("legend", null, "Stop when an id is there twice"), ids.map((i) => tick(`${i.columns.join(" + ")} in ${i.t}`, i.box)))), [closer("Cancel")]);
}
