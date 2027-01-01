// AI assistants on "Project settings": how to connect one, what it may receive, and what it did.
import { button, checkbox, checks, copyText, field, fold, form, get, h, input, notice, num, picks, plural, put, section, select, table, tick, toast, when } from "./core.js";
import { columnPicker } from "./columns.js";

const SEND = [
  ["results", "Results only", "Totals, averages, tests and scores. No rows, no names of people, no free text, and no number about a very small group."],
  ["rows", "Results and rows", "Single rows as well, for example to ask why one customer got this answer. Locked test rows stay out."],
];
const APPS = [["desktop", "Claude Desktop"], ["code", "Claude Code"]];

/** The three sections. They are made from one answer of the server. */
export async function assistantSections(app) {
  const home = `${app.home()}/assistants`, found = await get(home);
  const first = connect(found, home), second = receives(app, found, home);
  return [...(found.about.some((t) => t.open) ? [second, first] : [first, second]), did(app, found)]; // a question goes first
}

function connect({ connect: whole, seen, groups }, home) {
  const steps = h("ol", null), reads = checkbox(false), some = groups.filter((g) => g.key !== "projects"); // every other tool needs those
  const kinds = checks("Tools it gets", some.map((g) => [g.key, `${g.title} (${plural(g.tools.all, "tool")})`]), some.map((g) => g.key));
  let how = whole, kind = APPS[0][0];
  const show = () => {
    const text = h("pre", { tabindex: 0, "aria-label": kind === "code" ? "Command to copy" : "Text to copy" }, how[kind]), [first, ...rest] = how.steps[kind];
    steps.replaceChildren(
      h("li", null, first, text, h("p", null, button("Copy", () => copyText(how[kind])))),
      ...rest.map((words, i) => h("li", null, words, i === rest.length - 1 && [" For example: ", h("q", null, how.try)])));
  };
  show();
  const fewer = fold("Give it fewer tools", h("div", { class: "form" }, tick("It may only read", reads), h("small", null, "No table, model or report changes, and nothing is trained. What was worked out is still kept, to be faster next time, and so is the list of what it did. Both count toward disk space."), kinds, h("small", null, "The choice is part of the text above, so copy it again. What is left out does not exist for the assistant, and its instructions get shorter.")));
  fewer.addEventListener("change", async () => {
    const chosen = kinds.chosen;
    if (!chosen.length) return toast("Leave at least one kind of tool.", true);
    how = await get(`${home}/connection?read_only=${reads.checked}&tools=${chosen.length < some.length ? chosen.join() : ""}`);
    show();
  });
  return section("Work with an assistant", null,
    h("p", null, "An AI assistant such as Claude can work in this project: import, compare, train and explain. It asks before it does something that cannot be undone, and you see here what it did."),
    h("p", null, h("b", null, "Last seen: "), seen ? `${seen.app}, ${when(seen.time)}` : "none yet"),
    how.install && notice("warn", how.install),
    field("Which app?", select(APPS, kind, (key) => {
      kind = key;
      show();
    }), "Cursor and other apps take the same text as Claude Desktop, in a file of their own."),
    steps, fewer);
}

const firstOf = (names) => `${names.slice(0, 100).join(", ")}${names.length > 100 ? ` and ${names.length - 100} more` : ""}`;

function receives(app, found, home) {
  const send = picks("What may be sent", "send", SEND, found.send);
  const never = columnPicker("Columns that are never sent", [...new Set([...found.columns, ...found.never])], found.never, { hint: "For an assistant they do not exist, not even their names. A column with one of these names in its own is closed too, such as net income with income." });
  const allow = found.unsure.length > 0 && checks("Tables whose numbers may be sent", found.unsure.map((t) => [t, t]), found.allowed, "These were made with SQL, or without the column that says who a row is about. Nobody can tell how many people are behind their numbers, so it only gets the columns and the number of rows until you allow more. If you tick a table, its answers can show values of one person. A new version of the table asks again.");
  // For each table, which columns name people. A table is asked about once; the answers before are in the fold.
  const who = found.about.filter((t) => t.open || t.new.length || t.columns.length).map((t) => ({ ...t, node: t.columns.length
    ? checks(t.table, t.columns.map((c) => [c.column, c.values.length ? `${c.column}, such as ${c.values.join(", ")}` : c.column]), t.columns.filter((c) => c.people).map((c) => c.column))
    : h("p", null, h("b", null, t.table), " has no column that could name people.") }));
  const open = who.filter((t) => t.open), before = who.filter((t) => !t.open);
  const said = () => {
    const people = [], things = [];
    for (const t of who) {
      const ticked = t.node.chosen ?? [], was = t.columns.filter((c) => c.people).map((c) => c.column);
      const gone = was.filter((c) => !ticked.includes(c)), more = ticked.filter((c) => t.open || !was.includes(c));
      people.push(...((t.open && !ticked.length) || (t.new.length && !more.length) ? [t.table] : more.map((c) => `${t.table}.${c}`)));
      things.push(...gone.map((c) => `${t.table}.${c}`));
    }
    return { people, things };
  };
  const days = input(String(found.keep_days), { type: "number", min: 30, max: 3650, required: true });
  return section("What an assistant may receive", null,
    // Said once, where nobody has chosen yet and an assistant already asked for more.
    !found.chosen && found.refused && notice("info", "New: assistants now receive results only. One asked for rows and was refused. To allow rows, choose \"Results and rows\" and save."),
    form("Save the choice", async () => {
      await put(home, { send: send.value, never: never.chosen, keep_days: Number(days.value), ...(allow && { allow: allow.chosen }), ...said() });
      toast("Saved. It holds from the next question on.");
      app.reload();
    }, open.length > 0 && notice("warn", `Which columns name people in ${open.map((t) => t.table).join(", ")}? Look at the ticks below, change what is wrong, and save. Until then an assistant gets no numbers from there. Columns that name shops, machines or products need no tick. If a column of people has none, an assistant can get numbers of a single person.`), open.map((t) => [t.node, h("p", null, `All columns of ${t.table}: ${firstOf(t.names)}. When you save, an assistant also gets these names. They come from the first row of the file. If that row holds data instead, import the file again and set the row with the column names to 0.`)]), who.filter((t) => t.new.length).map((t) => notice("info", `New columns of ${t.table}: ${firstOf(t.new)}. An assistant gets their places, not their names. When you save, it also gets the names. If they are data and not names, import the file again and set the row with the column names to 0.`)), send.node, h("p", null, found.limits), h("p", null, found.goes_to), h("p", null, found.connected), allow,
    before.length > 0 && fold("Columns that name people, as you said before", before.map((t) => t.node)),
    fold(found.never.length ? `More choices: ${plural(found.never.length, "column")} never sent` : "More choices", never, field("Keep what assistants did for this many days", days, "From 30 to 3,650.")),
    found.databases && h("p", null, h("small", null, found.databases)),
    h("small", null, `Smallest group: ${num(found.smallest)}, as in the report. ${found.cannot}`)));
}

function did(app, { calls, total }) {
  const list = h("div");
  const show = (kind) => {
    const rows = kind === "changes" ? calls.filter((c) => c.changes && c.result === "done") : calls;
    list.replaceChildren(rows.length ? table([
      { key: "time", label: "When", render: (c) => when(c.time) },
      { key: "app", label: "App" },
      { key: "said", label: "What", wrap: true, render: (c) => [c.said, " ", place(app, c)] },
    ], rows, { label: "What the assistant did" }) : h("p", null, calls.length ? "Nothing was changed." : "Nothing yet. Every question of an assistant will be listed here, also those that were refused."));
  };
  show("all");
  return section("What the assistant did", calls.length > 0 && select([["all", "Everything"], ["changes", "Only changes"]], "all", show, { "aria-label": "Show" }),
    total > calls.length && h("p", null, h("small", null, `The last ${num(calls.length)} of ${num(total)}. All of them: ithax-ml log --assistant`)),
    list);
}

/** A link to what a call was about, while it is still there. */
function place(app, { tables = [], runs = [] }) {
  if (runs.length === 1) return h("a", { href: app.address("model", { run: runs[0] }) }, `Open run ${runs[0]}`);
  const name = tables.find((t) => app.view.tables[t]);
  return name && h("a", { href: app.address("data", { table: name }) }, `Open ${name}`);
}
