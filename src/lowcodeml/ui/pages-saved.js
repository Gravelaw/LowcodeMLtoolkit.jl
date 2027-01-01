// Where a table is saved: what was changed since the import, the way back, and keeping a version of its own.
import { blob, button, closer, copyText, dialog, facts, field, fold, form, get, h, input, inWords, list, notice, num, picks, plural, problem, save, select, size, table, tick, checkbox, toast, typeWords, url, when } from "./core.js";
import { sentBy } from "./sources.js";
import { brief } from "./columns.js";
import { describeStep } from "./pages-clean.js";
import { ruleWords, rulesList } from "./pages-rules.js";
import { newerNote, savedDialog, stampWords } from "./saved.js";

/** What differs from the import: steps, types that were changed and columns that are not used. */
export function changesOf(info) {
  const inFile = Object.fromEntries(Object.entries(info.renamed).map(([was, now]) => [now, was])), before = (c) => info.original.types[inFile[c] ?? c];
  const types = Object.entries(info.types).filter(([c, t]) => t !== before(c)).map(([column, now]) => ({ column, now, was: before(column) }));
  const unused = Object.keys(info.roles).filter((c) => info.roles[c] === "ignore");
  return { steps: info.steps, types, unused, rules: info.rules, count: info.steps.length + types.length, any: info.steps.length + types.length + unused.length + info.rules.length > 0 };
}
const sizeWords = (rows, columns) => `${plural(rows, "row")}, ${plural(columns, "column")}`;
const widthOf = (info) => Object.keys(info.types).length + info.derived.length;
/** The table before and after its fixes. Columns are named only when there are new ones. */
export function beforeAfter(info) {
  const words = (rows, columns) => (info.derived.length || widthOf(info) !== Object.keys(info.original.types).length ? sizeWords(rows, columns) : plural(rows, "row"));
  return changesOf(info).count > 0 && facts([["As imported", words(info.original.rows, Object.keys(info.original.types).length)], ["Now", info.counted ? words(info.rows, widthOf(info)) : "Not counted yet"]]);
}
/** Such as "after 3 changes (1,700 rows as imported)", or nothing. */
export const sinceImport = (info) => {
  const { count } = changesOf(info);
  return !count ? "" : `, after ${plural(count, "change")}${info.counted && info.rows !== info.original.rows ? ` (${plural(info.original.rows, "row")} as imported)` : ""}`;
};
/** The dialog of saved fixes for one table. `done(words)` is called when some were added to it. */
export const savedFixes = (app, name, info, done, renew) => {
  const steps = info.steps.map((step, i) => [i + 1, step]).filter(([, s]) => !["python", "cell"].includes(s.op) && !s.alone); // own Python has its own permission
  return savedDialog(app, "fixes", {
    name, renew, use: (_, words) => done(words),
    keep: steps.length > 0 && { steps: steps.map(([, s]) => describeStep(s)), given: (ticked) => ({ table: name, which: (ticked ?? []).map((n) => steps[n - 1][0]) }) },
  });
};
/** What the last step did, for the message after it was saved. */
export function savedWords(name, log) {
  const last = log.at(-1), gone = last ? last.before - last.after : 0;
  return !last ? `Saved. ${name} has no fixes left.` : `Saved in ${name} as fix ${log.length}. ${gone ? `${plural(gone, "row")} removed, ${num(last.after)} left.` : `All ${plural(last.after, "row")} kept.`}`;
}

/**
 * Everything that was changed, each with the way back. `done(words)` is called after something was undone.
 * Used on the Clean card and in the cleaning dialog, so both always say the same.
 * `change(step, i)`: open the form of a fix that is a formula.
 */
/** Why a corrected value is not put in, such as after an update of the table. */
const NOT_DONE = {
  absent: (s) => `no row has ${s.id} = ${s.is}.`, twice: (s) => `${s.id} = ${s.is} stands in more than one row.`, changed: (s) => `${s.column} holds another value there than ${s.old ?? "a blank"}.`,
};

export function changesList(app, name, info, done, change) {
  const { steps, types, unused, rules, any } = changesOf(info), said = h("div");
  if (!any) return null;
  const attempt = (work) => () => work().catch((error) => said.replaceChildren(problem(error)));
  const put = (next) => attempt(async () => {
    const { steps: log } = await app.act("steps", { table: name, steps: next, revision: app.view.revision });
    await done(log.length ? `Saved. ${name} has ${plural(log.at(-1).after, "row")} now.` : `Saved. ${name} has no fixes left.`);
  });
  const move = (i, by) => {
    const next = [...steps];
    next.splice(i + by, 0, ...next.splice(i, 1));
    return put(next);
  };
  const gone = (i) => (info.log[i] ? info.log[i].before - info.log[i].after : 0);
  const usual = (i) => (info.log[i]?.rounded ?? []).filter((c) => !info.log[i - 1]?.rounded?.includes(c));
  return h("div", { class: "changes" },
    steps.length > 0 && h("ol", null, steps.map((step, i) => h("li", null, h("span", { class: "mono", title: describeStep(step, true) }, describeStep(step)), gone(i) > 0 && h("small", null, ` ${plural(gone(i), "row")} removed`), info.log[i]?.not_done && h("small", { class: "warn" }, ` Changes nothing now: ${NOT_DONE[info.log[i].not_done](step)}`), info.log[i]?.apart > 0 && h("small", { class: "warn" }, ` ${plural(info.log[i].apart, "row")} ${info.log[i].apart === 1 ? "has" : "have"} no ID of ${info.log[i].apart === 1 ? "its" : "their"} own, so ${info.log[i].apart === 1 ? "it stands" : "each stands"} alone.`), usual(i).length > 0 && h("small", null, ` ${usual(i).join(", ")}: no exact decimals from here on, about 15 digits`), step.saved && h("small", null, ` from ${stampWords(step.saved)}`), h("div", { class: "tools" },
      i > 0 && button("Up", move(i, -1), "text", { "aria-label": `Move step ${i + 1} up` }),
      i < steps.length - 1 && button("Down", move(i, 1), "text", { "aria-label": `Move step ${i + 1} down` }),
      change && ["derive", "filter"].includes(step.op) && button("Change…", () => change(step, i), "text", { "aria-label": `Change step ${i + 1}` }),
      button("Undo", put(steps.filter((_, n) => n !== i)), "text", { "aria-label": `Undo step ${i + 1}` }))))),
    Object.entries(info.newer?.fixes ?? {}).map(([saved, version]) => newerNote(saved, version, () => savedFixes(app, name, info, done, { name: saved, version }))),
    (types.length > 0 || unused.length > 0) && h("ul", null,
      types.map(({ column, now, was }) => h("li", null, `${column} is read as ${typeWords(now)}, not ${typeWords(was)}`, h("div", { class: "tools" }, button("Undo", attempt(async () => {
        await app.act("types", { table: name, types: { [column]: was }, accept_blanks: true, revision: app.view.revision });
        await done(`Saved. ${column} is read as ${typeWords(was)} again.`);
      }), "text", { "aria-label": `Undo the type of ${column}` })))),
      unused.length > 0 && h("li", null, h("span", { title: unused.join(", ") }, `${brief(unused)}: not used, but still in the table`), h("div", { class: "tools" }, button(unused.length > 1 ? "Use them again" : "Use it again", attempt(async () => {
        await app.act("roles", { table: name, roles: Object.fromEntries(unused.map((c) => [c, null])), revision: app.view.revision });
        await done(`Saved. ${brief(unused)} ${unused.length > 1 ? "are" : "is"} used again.`);
      }), "text", { "aria-label": `Use ${brief(unused)} again` })))),
    rulesList(rules, ruleWords, (i) => attempt(async () => {
      await app.act("rules", { table: name, rules: rules.filter((_, n) => n !== i), revision: app.view.revision });
      await done("Saved. The rule is gone.");
    })), said);
}

/** Keep the table as it is now: as a second table, or as a file outside the app. */
export function saveAsDialog(app, name) {
  const info = app.view.tables[name], { tables, split, task } = app.view, { count } = changesOf(info), aside = split?.table === name ? split.rows.test : 0;
  const free = (start, taken) => {
    let next = start, n = 2;
    while (taken(next)) next = `${start} ${n++}`;
    return next;
  };
  const called = input(free(`${name} cleaned`.slice(0, 60), (n) => n in tables), { maxlength: 64, required: true }), kind = select([["xlsx", "Excel"], ["csv", "CSV, for any program"], ["parquet", "Parquet, for other data tools"], ["duckdb", "DuckDB, for SQL in other programs"]], "xlsx", null);
  const back = checkbox(false), backLine = tick(`Also undo the ${plural(count, "change")} in ${name}, so that it is as imported again`, back), models = ["classification", "regression", "survival"].includes(task);
  const kindField = field("Kind of file", kind), note = h("div", { class: "form" });
  const show = (what) => {
    kindField.hidden = what === "table";
    backLine.hidden = what !== "table" || !count;
    const all = aside > 0 && `It holds all rows, also the ${num(aside)} test rows. Do not judge a model of ${name} by what you see in them.`;
    note.replaceChildren(list((what === "table"
      ? ["The fixes become part of the new table. Later changes to one table do not touch the other.", all, models && count > 0 && `To predict new files, train on ${name} itself: its models repeat the fixes on every new file, and models of the copy do not.`]
      : [`The file goes into the folder ${app.view.folder}, under exports. You can also download it.`, all]).filter(Boolean)));
  };
  const choice = picks("Save it as", "as", [["table", "A new table in this project", "To chart, test and train on, beside the first one."], ["file", "A file", "For Excel or another program."]], "table", show);
  const body = form("Save", async (say) => {
    const wanted = called.value.trim();
    if (choice.value === "table") {
      const made = await app.run("save_copy", { table: name, name: wanted, restore: back.checked }, `Save ${wanted}`, { say, always: true });
      if (!made) return;
      close();
      toast(`Saved as the new table ${made.table}: ${sizeWords(made.rows, made.columns)}.${made.restored ? ` ${name} is as imported again.` : ` ${name} stays as it is.`}`);
      app.go("data", { table: made.table });
      return;
    }
    const file = `${wanted}.${kind.value}`, made = await app.run("save_file", { table: name, name: file }, `Write ${file}`, { say, always: true });
    if (!made) return;
    body.replaceChildren(...[h("p", { class: "lead" }, `Saved ${plural(made.rows, "row")} as ${made.file}`), facts([["On this computer", h("code", null, made.path)], ["Size", size(made.bytes)]]), made.notes?.length > 0 && notice("warn", "Good to know:", list(made.notes)),
      h("div", { class: "row" }, button("Download", async () => save(await blob(`${app.home()}/exports/${url(made.file)}`), made.file), "main"), button("Copy the path", () => copyText(made.path)), button("Close", () => close()))].filter(Boolean));
  }, choice.node, field("Name", called), kindField, backLine, note);
  const { close } = dialog(`Save ${name} as…`, body, [closer("Cancel")]);
  show("table");
  called.select();
}

/** Where everything about a table is on this computer, and its history. */
export async function whereDialog(app, name, remove) {
  const info = app.view.tables[name], { source, options } = info, audit = await get(`${app.home()}/audit`), { folder } = app.view, bit = folder.includes("\\") ? "\\" : "/";
  const path = (...parts) => [folder, ...parts].join(bit), place = (text, where) => [text, " ", h("code", null, where)], { any } = changesOf(info), made = source.inputs || source.copied;
  const { close } = dialog(`Where ${name} is saved`, [
    facts([
      source.live ? ["From databases", `${source.live.map((s) => `${s.table} of ${s.connection}`).join(" and ")}. Asked on ${when(source.live[0].time)}. The app only reads there.`] : source.remote ? ["From a database", `${source.name}${source.remote.table_version == null ? "" : `, version ${source.remote.table_version}`}, ${source.remote.where || "all rows"}. Asked on ${when(source.remote.started)}. The app only reads there.`] : [made ? "Made from" : "Your file", made ? source.name : [info.place ? h("code", null, info.place.path) : source.name, ". The app reads it and never changes it."]],
      ["The rows as imported", place("Kept in the project and never changed.", path("data", info.id))],
      ["Size", `${size(audit.sizes[name])}, with the copies that the app makes to read them faster`],
      ["Your changes", any ? place("Saved each time you press Save, as a list that is applied to those rows.", path("project.toml")) : "None yet. They would be saved as a list that is applied to those rows."],
      ["The whole project", place("Tables, models, charts you kept and this list. Copy the folder to keep a backup.", folder)],
    ]),
    h("div", { class: "row" }, button("Copy the folder's path", () => copyText(folder)), button("Save as a new table or file…", () => {
      close();
      saveAsDialog(app, name);
    })),
    source.copied?.steps.length > 0 && [h("h3", null, "Fixes that were already in it"), list(source.copied.steps.map((s) => describeStep(s)))],
    source.remote && fold("The query that the database got", h("pre", null, source.remote.query)),
    source.live && sentBy(source.live),
    source.inputs && [h("h3", null, "Query"), h("pre", null, options.sql)],
    info.notes.length > 0 && [h("h3", null, "From the import"), list(info.notes.map(inWords))],
    h("h3", null, "Events"), table([{ key: "time", label: "When", render: (e) => when(e.time) }, { key: "title", label: "Event" }], audit.events.filter((e) => e.table === name).toReversed().slice(0, 20)),
    fold("For the record", facts([["Added", when(info.imported)], ["SHA-256", h("code", null, source.sha256)], ["Snapshot", h("code", null, info.id)], !source.inputs && Object.keys(options).length > 0 && ["Options", JSON.stringify(options)]])),
    h("p", null, button("Remove this table…", () => {
      close();
      remove();
    }, "text")),
  ]);
}

/** On Explore: what stays by itself, and what has to be kept. */
export function whatStays(app, name) {
  const { count } = changesOf(app.view.tables[name]);
  return fold("What is saved here", list([
    `Nothing on this page changes ${name}.${count ? ` It is shown with the ${plural(count, "change")} you made on the Data page.` : ""}`,
    "Charts and answers stay while the app is open in this tab. Add to report keeps one for good.",
    "Every test is noted by itself in the list of tests, because the number of tests matters for how far to trust them.",
    "Groups and unusual rows are saved by themselves and stay in their list. They can also be saved as a new table.",
  ]), h("p", null, h("a", { href: app.address("report") }, "Open the report")));
}

/** In the project's settings: whether tables are kept as DuckDB or Parquet files, and all of them as files to take away. */
export function storedTables(app, stored) {
  const names = { duckdb: "DuckDB files", parquet: "Parquet files" }, other = stored.other_form;
  return fold("Stored tables", facts([["Stored as", names[stored.form]], ["Size", `${size(stored.bytes)} in ${plural(stored.files, "file")}`],
    other > 0 && ["In the other form", `${plural(other, "file")}, ${size(stored.other_bytes)}. ${other === 1 ? "It works" : "They work"} as before.`],
    stored.given > 0 && ["Imported Parquet files", `${plural(stored.given, "file")}, ${size(stored.given_bytes)}. Imported files stay as they were given.`]]),
  h("div", { class: "row" }, button("Change how tables are stored…", () => storageDialog(app, stored, names)),
    Object.keys(app.view.tables).length > 0 && button("Save all tables as files…", () => saveAllDialog(app))));
}

function storageDialog(app, stored, names) {
  const move = checkbox(true), line = h("div"), left = (form) => (form === stored.form ? stored.other_form : stored.files - stored.other_form);
  const show = (form) => line.replaceChildren(
    ...(left(form) ? [tick(`Also convert the ${plural(left(form), "file")} stored so far. You can stop at any time and go on later.`, move),
      h("p", { class: "soft" }, `The tables take ${size(stored.bytes)} now, and about as much afterwards; small ones take more as DuckDB files. Converting needs ${size(stored.needs)} of free space for a while. ${size(stored.disk_free)} are free.`)] : []),
    ...(form === "duckdb" && stored.older_apps ? [h("p", { class: "warn" }, h("b", null, "For good: "), "older versions of Ithax-ML can never open this project again, also when you go back to Parquet files.")] : []));
  const chosen = picks("Store tables as", "storage", [
    ["duckdb", names.duckdb, "One database file for each table. Programs that use DuckDB 1.4 or newer can open them."],
    ["parquet", names.parquet, "Most other data tools can open them. Adding, changing and splitting large tables is faster."],
  ], stored.form, show);
  const { close } = dialog("How tables are stored", form("Save", async (say) => {
    const { value } = chosen, moves = left(value) > 0 && move.checked;
    // The job chooses the form itself: when the project is busy, nothing is changed.
    const done = moves ? await app.run("convert_storage", { form: value }, "Convert the stored tables", { say, at: app.address("project") }) : void (await app.act("set_storage", { form: value }));
    if (moves && !done) return;
    close();
    await app.reload(); // the message comes when the page shows the change
    toast([`Tables are stored as ${names[value]}.`, ...(done ? [
      `${plural(done.converted, "file")} converted, ${size(done.before)} before and ${size(done.bytes)} now.`,
      done.cannot.length && `Still Parquet, because a DuckDB file cannot hold it exactly: ${done.cannot.join(", ")}.`,
      done.still_open.length && `Another program has the old file open, so it goes next time: ${done.still_open.join(", ")}.`,
      done.failed.length && `Not converted, because its file cannot be read or written: ${done.failed.join(", ")}.`] : [])].filter(Boolean).join(" "), done?.failed.length > 0);
  }, h("p", null, "Rows, splits and models are the same in both forms. Imported files stay as they were given."), chosen.node, line), [closer("Cancel")]);
  show(stored.form);
}

function saveAllDialog(app) {
  const kind = select([["parquet", "Parquet, for other data tools"], ["csv", "CSV, opens in Excel"], ["duckdb", "DuckDB, for SQL in other programs"]], "parquet", null);
  const body = form("Save all tables", async (say) => {
    const made = await app.run("save_tables", { kind: kind.value }, "Save all tables as files", { say, always: true });
    if (!made) return;
    body.replaceChildren(h("p", { class: "lead" }, `Saved ${plural(made.files.length, "table")}`), facts([["On this computer", h("code", null, made.folder)], ["Size", size(made.bytes)]]),
      h("div", { class: "row" }, button("Copy the path", () => copyText(made.folder)), button("Close", () => close())));
  }, h("p", null, "Every table becomes a file with all its rows, also its test rows. The tables here stay as they are."), field("Kind of file", kind));
  const { close } = dialog("Save all tables as files", body, [closer("Cancel")]);
}
