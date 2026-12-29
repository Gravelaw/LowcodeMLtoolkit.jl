// Adding data: choose one or several files, look into them, name the tables, and add them one after another or as one.
import { ApiError, button, checkbox, closer, del, dialog, field, fitting, form, get, grouped, h, input, notice, num, picks, plural, post, problem, select, size, start, tell, tick, toast, upload, url } from "./core.js";
import { icon } from "./icons.js";
import { databases } from "./pages-connect.js";
import { asOneMoment } from "./pages-clean.js";
import { canAsk, partsOf, preview } from "./pages-look.js";
import { againDialog } from "./pages-again.js";

export const KINDS = ".csv,.tsv,.txt,.xlsx,.xls,.xlsm,.xlsb,.ods,.json,.jsonl,.ndjson,.parquet,.sqlite,.sqlite3,.db,.duckdb,.ddb,.sav,.zsav,.por,.sas7bdat,.xpt,.dta,.gz,.zip".split(",");
const TYPES = ".types.json"; // customers.csv.types.json holds the types of customers.csv
export const usable = (label) => !label.endsWith(TYPES) && KINDS.some((kind) => label.toLowerCase().endsWith(kind));
const ICONS = { xlsx: "table", xls: "table", xlsm: "table", xlsb: "table", ods: "table", parquet: "stack", sqlite: "data", sqlite3: "data", db: "data", duckdb: "data", ddb: "data", zip: "stack" };
const iconOf = (kind) => ICONS[kind] ?? "sheet";
const joined = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
const columnsOf = (result) => result.columns.map((c) => c.toLowerCase()).sort().join("\n");

const TOGETHER = "from_file"; // the usual name of the column that says where a row came from
const PASTED = 5 * 1024 * 1024;

/** `as` is the table that the first file replaces, and `file` one of an approved folder to begin with: { root, file }. `from` is "database" to begin there. */
export function addData(app, { as = null, file: first = null, from = "file" } = {}) {
  const project = app.id, here = location.hash, names = Object.keys(app.view.tables);
  const like = select([["", "Work it out from the file"], ...names.map((n) => [n, `Same as "${n}"`])], "", () => files.forEach((f) => f.view.read()));
  let files = [], running = false, leaving = false, open = null, mode = "many";
  let queue = Promise.resolve(); // files are sent and read one after another
  const beside = new Map(); // files with types, by the name of the file that they belong to

  // ---- choosing

  /** A table name that nothing else here has. */
  function free(words) {
    const wanted = words.replace(/[^A-Za-z0-9 _-]+/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 64) || "table";
    const taken = new Set(files.flatMap((f) => [f.name, ...f.view.parts.map((p) => p.name)]).map((n) => n.value.trim().toLowerCase()));
    let name = wanted;
    for (let i = 2; taken.has(name.toLowerCase()); i++) name = `${wanted.slice(0, 60)}_${i}`;
    return name;
  }
  /** `more`: `first`, a file that stands for a whole folder, `folder`, or `pasted`. */
  function add(key, source, label, bytes, more = {}) {
    if (files.some((f) => f.key === key)) return;
    const name = input(as && !files.length ? as : free(label.replace(/\.gz$/i, "").replace(/\.[^.]+$/, "")), { maxlength: 64, "aria-label": `Table name for ${label}`, oninput: () => {
      hint(file);
      // A name that is taken brings the types and settings of that table along.
      if (file.follows !== followed(file)) file.view.read();
    } });
    const file = { key, source, label, bytes, name, hint: h("small"), mark: h("small", { class: "wide warn" }), ...more };
    file.view = preview(file, app, project, {
      like: () => (file.follows = followed(file)),
      others: () => files.filter((f) => f !== file && !f.done).map((f) => f.view),
      same: (code) => files.filter((f) => f !== file && !f.done && f.view.open().some((q) => q.code === code && q.setting)).map((f) => f.view),
      together: () => mode === "one" && units().length > 1,
      free, onward: () => box.querySelector(".go > .main"),
      changed: () => {
        if (!running) box.querySelector("form > [role=alert]").replaceChildren(); // what it said may be settled now
        if (open && open !== file) open.view.draw(); // it may offer one answer for both
        draw();
      },
    });
    if (catalog && file.view.kind === "sas7bdat") file.view.chosen.catalog = catalog.source;
    files.push(file);
    open ??= file;
    queue = queue.then(() => files.includes(file) && file.view.settled());
  }
  const followed = (file) => like.value || (names.includes(file.name.value.trim()) ? file.name.value.trim() : null);
  /** SAS keeps names for codes in a file of their own. It is no table, but goes with the SAS files. */
  let catalog = null;
  async function addCatalog(file) {
    const sent = await upload(project, file, () => {});
    if (!sent) return;
    catalog = { key: sent.upload, source: { upload: sent.upload } };
    for (const f of files) if (f.view.kind === "sas7bdat") f.view.answer({ catalog: catalog.source });
    const leave = button("Leave it out", () => {
      forget({ view: {}, source: catalog.source });
      catalog = null;
      for (const f of files) if (f.view.kind === "sas7bdat") f.view.answer({ catalog: null });
      note.replaceChildren();
    }, "text");
    note.replaceChildren(h("p", null, `${file.name} gives the names for the codes of the SAS files. `, leave));
  }
  const isCatalog = (name) => name.toLowerCase().endsWith(".sas7bcat");
  function addFiles(chosen) {
    if (running) return;
    const names_ = [...chosen].find((f) => isCatalog(f.name));
    if (names_) addCatalog(names_).catch((error) => note.replaceChildren(problem(error)));
    chosen = [...chosen].filter((f) => f !== names_);
    if (!chosen.length) return;
    for (const f of chosen) if (f.name.endsWith(TYPES)) beside.set(f.name.slice(0, -TYPES.length), f);
    const wrong = chosen.filter((f) => !usable(f.name) && !f.name.endsWith(TYPES)).map((f) => f.name);
    for (const f of chosen) if (usable(f.name)) add(`${f.name}/${f.size}/${f.lastModified}`, { upload: f }, f.name, f.size);
    note.replaceChildren(...(wrong.length ? [notice("warn", `Left out: ${joined(wrong)}. Use CSV, TSV, Excel, JSON, Parquet, SQLite, DuckDB, SAS, SPSS, Stata, gz or zip files. For a folder, open it and choose the files in it.`)] : []),
      ...[...beside.keys()].filter((name) => !files.some((f) => f.label === name)).map((name) => notice("warn", `${name}${TYPES} holds the types of ${name}. Choose ${name} too.`)));
    for (const f of files) {
      if (f.done || !beside.has(f.label) || !(f.source.upload && !f.pasted)) continue;
      const seen = f.view.seen || f.view.error;
      f.beside = beside.get(f.label);
      beside.delete(f.label);
      f.typed = true;
      if (seen) f.view.read();
    }
    if (!wrong.length && files.length) tell(`${plural(files.length, "file")} chosen: ${joined(files.map((f) => f.label))}.`);
    draw();
  }
  function addPasted(text) {
    if (running || !text.trim()) return;
    if (text.length > PASTED) return note.replaceChildren(notice("warn", `This is more than ${size(PASTED)}. Save it as a file and choose that.`));
    const label = "pasted table.tsv", blob = new File([text], label, { type: "text/tab-separated-values" });
    add(`pasted/${files.length}/${text.length}`, { upload: blob }, label, blob.size, { pasted: true });
    open = files.at(-1);
    paste.value = "";
    pasting(false);
    tell("The pasted table is shown below.");
    draw();
  }
  /** What the app copied for this dialog and nobody needs any more. */
  const forget = (file) => {
    file.view.cancel?.();
    if (typeof file.source.upload === "string" && !file.gone) del(`projects/${url(project)}/uploads/${file.source.upload}`).catch(() => {});
    file.gone = true;
  };
  const remove = (file) => {
    files = files.filter((f) => f !== file);
    forget(file);
    if (open === file) open = files[0] ?? null;
    draw();
  };
  const hint = (file) => {
    const wanted = file.name.value.trim(), old = !file.done && names.includes(wanted) ? app.view.tables[wanted] : null;
    file.hint.className = old ? "warn" : "";
    file.hint.replaceChildren(...(old ? [`Replaces the ${plural(old.original.rows, "row")} of ${wanted}. Its fixes, types and uses stay. `, button("Keep both", () => {
      let n = 2;
      while (names.includes(`${wanted}_${n}`) || files.some((f) => f.name.value.trim() === `${wanted}_${n}`)) n += 1;
      file.name.value = `${wanted}_${n}`;
      file.name.dispatchEvent(new Event("input"));
      file.name.focus();
    }, "text", { "aria-label": `Keep both ${wanted} and ${file.label}` })] : []));
    label();
  };
  /** The tables that would come out: one for each file, or for each ticked part of it. */
  const units = () => files.flatMap((file) => {
    const ticked = file.view.ticked();
    if (ticked.length > 1) return ticked.filter((p) => !p.done).map((part) => ({ file, part, name: part.name, label: `${part.title} in ${file.label}` }));
    return file.done ? [] : [{ file, part: ticked[0] ?? null, name: file.name, label: file.label }];
  });
  const rowsOf = (name) => app.view.tables[name.value.trim()]?.original.rows;
  /** The button says what it will do. */
  const label = () => {
    const go = box?.querySelector(".go > .main"), all = units(), one = all.length < 2 || mode === "one";
    const old = all.filter((u) => rowsOf(u.name) != null), added = all.length - old.length;
    const single = mode === "one" && all.length > 1 ? together.name : all[0]?.name;
    if (go) go.textContent = one ? (single && rowsOf(single) != null ? `Replace ${single.value.trim()}` : "Add table") : [added && `Add ${plural(added, "table")}`, old.length && `${added ? "replace" : "Replace"} ${plural(old.length, "table")}`].filter(Boolean).join(", ");
  };

  // ---- several parts as one table

  const together = { name: input("", { maxlength: 64, oninput: () => label() }), column: input(TOGETHER, { maxlength: 64 }), said: h("div", { class: "form" }), node: h("div", { class: "form", hidden: true }), touched: false };
  together.name.addEventListener("input", () => { together.touched = true; });
  const cards = h("div");
  function drawTogether() {
    const all = units(), several = all.length > 1 && !files.some((f) => f.done);
    together.node.hidden = !several;
    if (!several) return;
    if (!together.touched) together.name.value = files.length === 1 ? files[0].name.value : common(files.map((f) => f.name.value));
    if (cards.dataset.count !== `${all.length}${mode}`) {
      cards.dataset.count = `${all.length}${mode}`;
      const held = cards.contains(document.activeElement);
      cards.replaceChildren(picks("What comes out", "comes-out", [["many", `Keep ${num(all.length)} tables`, "Each one becomes a table of its own."], ["one", "Make one table", "All rows under each other, with a column that says where each one came from."]], mode, (value) => {
        mode = value;
        for (const f of files) f.view.draw();
        draw();
      }).node);
      if (held) cards.querySelector("input:checked").focus();
    }
    more.hidden = mode !== "one";
  }
  /** What the names have in common at the start: "sales" for sales_2023 and sales_2024. */
  function common(all) {
    let n = 0;
    while (all.every((name) => n < name.length && name[n] === all[0][n])) n += 1;
    return all[0].slice(0, n).replace(/[^A-Za-z]+$/, "") || "together";
  }
  const more = h("div", { class: "form" }, h("div", { class: "row" }, field("Table name", together.name), field("Column that says where a row came from", together.column)), together.said);
  together.node.append(cards, more);
  /** The parts are not alike: which ones, and what can be done about it. `about` keeps the answer. */
  function askDiffer(error, about) {
    const pairs = Object.entries(error.details.find((d) => d.renamed)?.renamed ?? {}), ticks = pairs.map(([there, name]) => [there, name, checkbox(true)]);
    const go = () => {
      about.differ = "keep";
      about.same = Object.fromEntries(ticks.filter(([,, t]) => t.checked).map(([there, name]) => [there, name]));
      box.querySelector(".go > .main").click();
    };
    const parts = error.details.filter((d) => d.part), twice = error.details.filter((d) => d.same_file);
    return h("div", { class: "notice warn", role: "group", "aria-label": "The parts are not alike" }, h("p", null, h("b", null, "The parts are not alike."), " Nothing was added yet."),
      h("ul", null, parts.slice(0, 5).map((d) => h("li", null, `${d.part}: ${[d.lacks.length && `has no ${joined(d.lacks.slice(0, 6))}`, d.more.length && `has ${joined(d.more.slice(0, 6))}, which most others lack`].filter(Boolean).join(", and ")}.`)),
        parts.length > 5 && h("li", null, `${parts.length - 5} more differ.`), twice.map((d) => h("li", null, `${joined(d.same_file)} are the same file. Remove one of them, or its rows count twice.`))),
      ticks.map(([there, name, t]) => tick(`${there} is ${name} under another name`, t)),
      h("div", { class: "row" }, button("Make one table all the same", go), parts.length > 0 && h("small", null, "What a part lacks is left blank.")));
  }

  // ---- the list of files

  /** The files that have other columns than most, or than the first when no layout is more common. */
  function mark() {
    const read = files.filter((f) => f.view.seen && f.view.parts.length < 2), layout = (f) => f.view.seen.columns.map((c) => c.name.toLowerCase()).sort().join("\n");
    const usual = read.length > 1 && [...grouped(read, layout).values()].reduce((a, b) => (b.length > a.length ? b : a));
    for (const f of files) {
      f.mark.textContent = "";
      if (!usual || !read.includes(f) || usual.includes(f)) continue;
      const mine = f.view.seen.columns.map((c) => c.name), theirs = usual[0].view.seen.columns.map((c) => c.name);
      const lacks = theirs.filter((c) => !mine.includes(c)), extra = mine.filter((c) => !theirs.includes(c)), some = (list) => list.slice(0, 3).join(", ") + (list.length > 3 ? " …" : "");
      f.mark.textContent = `Another layout than ${usual.length > 1 ? "the others" : usual[0].label}: ${[lacks.length && `has no ${some(lacks)}`, extra.length && `has ${some(extra)}`].filter(Boolean).join(", ")}.`;
    }
  }
  const rows = h("ul", { class: "adding", "aria-label": "Chosen files" });
  const note = h("div", { role: "status" });
  /** The line of one file. It stays in the page, so that nobody loses the field they are typing in. */
  function lineOf(f) {
    f.about = h("small");
    f.fold = button([h("span", { class: "file" }, icon(f.folder ? "folder" : iconOf(f.label.split(".").at(-1).toLowerCase()), 20), h("span", null, f.label), f.about)], () => {
      open = open === f ? null : f;
      draw();
    }, "file-open");
    f.count = h("small");
    f.said = h("small", { class: "wide warn" });
    f.view.node.classList.add("wide");
    return h("li", null, f.fold, h("div", null, f.name, f.hint, f.count), button("Remove", () => remove(f), "text", { "aria-label": `Remove ${f.label}` }), f.mark, f.said, f.view.node);
  }
  function line(f) {
    f.line ??= lineOf(f);
    hint(f);
    const several = f.view.ticked().length > 1, shut = f !== open || Boolean(f.done);
    f.about.textContent = f.done ? (f.old != null ? `Replaced, ${plural(f.done.rows, "row")} instead of ${num(f.old)}` : `Added, ${plural(f.done.rows, "row")}`) : f.folder ? `Shown below: ${f.first.file.split("/").at(-1)}` : [size(f.bytes), f.typed && "with its types", f.view.words()].filter(Boolean).join(", ");
    f.fold.setAttribute("aria-expanded", String(!shut));
    f.fold.disabled = Boolean(f.done);
    f.name.hidden = f.hint.hidden = Boolean(f.done) || several || (mode === "one" && units().length > 1);
    f.count.textContent = f.done ? (several ? "" : f.done.table) : several ? `${plural(f.view.ticked().length, partsOf(f.label))} chosen` : "";
    f.line.children[2].hidden = Boolean(f.done);
    f.said.textContent = f.done || !shut ? "" : f.view.error ? f.view.error.message : f.view.open().length || f.view.fits || f.view.more ? "This file has a question. Open it to answer." : "";
    f.view.node.hidden = shut;
    return f.line;
  }
  function draw() {
    mark();
    rows.hidden = !files.length;
    folder.node.classList.toggle("some", files.length > 0);
    const lines = files.map(line);
    for (const n of [...rows.children]) if (!lines.includes(n)) n.remove();
    lines.forEach((n, i) => rows.children[i] !== n && rows.insertBefore(n, rows.children[i] ?? null));
    drawTogether();
    label();
    folder.draw();
  }

  const picker = h("input", { type: "file", multiple: true, hidden: true, accept: [...KINDS, ".sas7bcat"].join(","), "aria-label": "Choose files", onchange: () => {
    addFiles([...picker.files]);
    picker.value = ""; // the list below says what is chosen, and the same file can be chosen again
  } });
  const paste = h("textarea", { rows: 4, class: "mono", "aria-label": "Pasted table", placeholder: "Paste the cells here, with their names in the first row", onpaste: (e) => {
    const text = e.clipboardData?.getData("text/plain");
    if (!text?.includes("\n") || paste.value) return; // a word is still being typed
    e.preventDefault();
    addPasted(text);
  } });
  const pasteBox = h("div", { class: "form", hidden: true }, paste, h("div", { class: "row" }, button("Use this table", () => addPasted(paste.value)), button("Cancel", () => pasting(false), "text")));
  const ways = h("div", { class: "row" }, button("Choose files…", () => picker.click()), button("Paste a table…", () => pasting(true)));
  function pasting(on) {
    pasteBox.hidden = !on;
    for (const n of drop.children) if (n !== pasteBox && n !== picker) n.hidden = on;
    (on ? paste : ways.lastElementChild).focus();
  }
  const drop = h("div", { class: "drop" }, icon("upload", 36), h("b", null, "Drop files here"), ways, picker, pasteBox, h("small", null, "CSV, TSV, Excel, JSON, Parquet, SQLite, DuckDB, SAS, SPSS or Stata, also packed as zip or gz. You see each file before it is added."));
  const last = before; // opening the dialog begins at the files of this computer and forgets it
  const folder = places(app, drop, {
    find: (root, path) => files.find((f) => f.key === `${root}:${path}`),
    add: (root, entries) => {
      for (const [path, e] of entries) add(`${root}:${path}`, { root, file: path }, e.name, e.bytes);
      draw();
    },
    whole: (root, path, name, entries, kind) => {
      add(`folder ${root}:${path}`, { folder: { root, path }, files: `*.${kind}` }, `${name || root}, all ${kind} files`, null, { folder: true, first: { root, file: entries[0][0] } });
      const made = files.at(-1);
      made.name.value = "";
      made.name.value = free(name || root);
      open = made;
      draw();
    },
    remove,
  });

  // ---- adding

  const place = (say, words) => (text, ...rest) => say(words ? `${words}: ${text}` : text, ...rest);
  /** What the job is told of one table, or of all as one. */
  function told(unit, all) {
    const { file, part } = unit, { sql, ...settings } = file.view.chosen;
    const params = { name: unit.name.value.trim(), like: like.value || null, types: file.view.types, ...settings, ...file.view.fits?.read() };
    if (file.folder) return ["import_together", { ...params, ...file.source, ...answered(file) }];
    const rest = all.some((u) => u !== unit && u.file === file && !u.done);
    return ["import", { ...params, ...file.source, sql: sql ?? null, sheet: part?.title ?? null, keep: rest }];
  }
  const answered = (about) => ({ differ: about.differ ?? null, same: about.same ?? null });
  const asOne = (all) => ["import_together", { name: together.name.value.trim(), like: like.value || null, types: Object.assign({}, ...files.map((f) => f.view.types)), ...answered(together), ...together.fits?.read(),
    source_column: together.column.value.trim() === TOGETHER ? null : together.column.value.trim(),
    sources: all.map(({ file, part }) => ({ ...file.source, sheet: part?.title ?? null, settings: file.view.chosen })) }];

  /** The first thing that only the person can answer, or null. */
  function unanswered() {
    const file = files.find((f) => !f.done && (f.view.open().length || (f.view.error && !f.view.fits)));
    if (!file) return null;
    open = file;
    file.view.draw();
    draw();
    const [question] = file.view.open(), group = question && file.view.node.querySelector(".notice.warn");
    const words = question ? `Answer this first: ${group?.getAttribute("aria-label") ?? question.text}` : files.length > 1 ? `${file.label} cannot be read. Fix it or remove it.` : "This file cannot be read. The reason is below its name.";
    return Object.assign(new ApiError({ title: files.length > 1 && question ? `${file.label}: ${words}` : words }), { at: group?.querySelector("button") ?? file.view.node });
  }
  async function addAll(say) {
    if (!files.length) throw new ApiError({ title: "Choose a file first." });
    try {
      running = true; // closing the dialog does not call it off
      for (const f of files) {
        if (f.done) continue;
        if (files.length > 1) say(`Reading ${f.label}`);
        if (!(await f.view.settled(place(say, files.length > 1 && f.label)))) return void note.replaceChildren(h("p", null, "Stopped. Nothing was added yet."));
      }
    } finally {
      running = false;
    }
    const all = units();
    if (!all.length) throw new ApiError({ title: files.some((f) => f.done) ? "Everything is added." : "Tick at least one part." });
    const stop = unanswered();
    if (stop && !box.open) {
      files.forEach(forget);
      return toast(`Nothing was added. ${stop.message}`, true);
    }
    if (stop) {
      setTimeout(() => { // after the reason is shown below
        stop.at.scrollIntoView({ block: "center" });
        stop.at.focus({ preventScroll: true });
      });
      throw stop;
    }
    const one = mode === "one" && all.length > 1, wanted = (one ? [together] : all).map((u) => u.name.value.trim().toLowerCase());
    const empty = wanted.indexOf("");
    if (empty >= 0) throw Object.assign(new ApiError({ title: "Give the table a name." }), { control: (one ? [together] : all)[empty].name });
    const used = [...files.filter((f) => f.done).map((f) => f.done.table.toLowerCase()), ...wanted], twice = wanted.find((n) => used.indexOf(n) !== used.lastIndexOf(n));
    if (twice) throw Object.assign(new ApiError({ title: `Two files have the table name "${twice}". Give each its own name.` }), { control: all.findLast((u) => u.name.value.trim().toLowerCase() === twice).name });
    const stay = (event) => event.preventDefault(); // the files that wait are only known to this page
    if (all.length > 1) addEventListener("beforeunload", stay);
    running = what.disabled = true;
    note.replaceChildren();
    together.said.replaceChildren();
    const done = [];
    let stopped = false, wrong = null;
    try {
      for (const [i, unit] of (one ? [{ all: true, name: together.name, label: together.name.value }] : all).entries()) {
        const { file, part } = unit, before_ = rowsOf(unit.name);
        try {
          const [kind, params] = unit.all ? asOne(all) : told(unit, all), many = !one && all.length > 1;
          const { result } = await start(project, kind, params, `Add ${unit.name.value.trim()}`, place(say, many && `Table ${i + 1} of ${all.length}, ${unit.label}`));
          if (!result) {
            stopped = true;
            break;
          }
          unit.done = result;
          await oneMoment(result, unit.all ? files : [file]);
          done.push({ result, old: before_ ?? null });
          if (part) part.done = result;
          for (const f of unit.all ? files : [file]) {
            if (!unit.all && f.view.ticked().some((p) => !p.done) && f.view.ticked().length > 1) continue;
            Object.assign(f, { done: result, old: before_ ?? null, gone: true });
          }
          if (all.length > 1 && app.id === project) app.menu().catch(() => {}); // the import went well, whatever the menu shows
        } catch (error) {
          wrong ??= error;
          failed(unit, error, all);
          if (error.code === "offline") break;
        }
        draw();
      }
    } finally {
      removeEventListener("beforeunload", stay);
      running = what.disabled = false;
      draw();
    }
    finish(done, stopped, wrong, one ? 1 : all.length);
  }
  /** Make the column of date and time that somebody ticked in the preview. The table is there, whatever comes of it. */
  async function oneMoment(made, from) {
    const pair = from.map((f) => f.view.joined()).find((p) => p && made.columns.includes(p.day) && made.columns.includes(p.clock));
    if (!pair) return;
    await post(`projects/${url(project)}/actions/steps`, { table: made.table, steps: [asOneMoment(app, pair)] }).catch((error) => toast(`${made.table} was added, but without the column of date and time. ${error.message}`, true));
  }
  function failed(unit, error, all) {
    // A question about one part has its name in front.
    const file = unit.file ?? (canAsk(error) && all.find((u) => [u.part?.title, u.file.label].some((name) => name && error.message.startsWith(name)))?.file);
    if (file) {
      open = file;
      return error.code === "parts_differ" ? file.view.put(askDiffer(error, file)) : file.view.refuse(error);
    }
    together.fits = error.code === "misfits" ? fitting(error) : null;
    return together.said.replaceChildren(...(error.code === "parts_differ" ? [askDiffer(error, together)] : together.fits ? [notice("warn", "Some values do not fit yet. Nothing was added. Choose what happens to them, then press the button again."), together.fits.node] : [problem(error)]));
  }
  function finish(done, stopped, wrong, wanted) {
    const before_ = files.filter((f) => f.done).length, added = done.map((d) => d.result), replaced = done.filter((d) => d.old != null).length;
    results.push(...done);
    const count = `${results.length} of ${results.length + wanted - done.length} tables ${results.length === 1 ? "was" : "were"} added`;
    if (!box.open) return away(added, stopped, wrong, wanted > 1 ? count : "", replaced);
    if (stopped) {
      if (wanted > 1) note.replaceChildren(h("p", null, `Stopped. ${count}.`));
    } else if (wrong) {
      const asks = files.find((f) => !f.done && (f.view.open().length || f.view.fits || f.view.more)) || together.said.querySelector("button, select");
      const first = (together.said.childElementCount && mode === "one" ? together.said : open?.view.node)?.querySelector(".notice button, fieldset select, .notice");
      first?.scrollIntoView({ block: "nearest" });
      if (first?.matches("button, select")) first.focus({ preventScroll: true });
      if (wanted === 1 && before_ === 0 && asks) return; // the question stands below the file
      throw new ApiError({ title: wanted > 1 ? `${count}. The reason is below each file that is missing. Fix it or remove the file, then press the button again.` : "Nothing was added. The reason is below." });
    } else if (results.length > 1) finished(results.map((r) => r.result), results.filter((r) => r.old != null).length);
    else {
      if (old(added)) toast(`Replaced ${added[0].table}. ${old(added)}`, false, { words: "Update everything…", act: () => againDialog(app, added[0].table, true) });
      else if (added[0].compared?.says.length) toast(`Added ${added[0].table}. ${plural(added[0].compared.says.length, "difference")} from ${added[0].compared.with}, listed under File.`);
      leave("data", { table: added[0].table });
    }
  }
  const results = []; // every table that this dialog made

  /** The dialog was closed in the meantime: say how it ended, and do not take the person away from their work. */
  function away(added, stopped, wrong, count, replaced) {
    const at = added.length ? app.address("data", { table: added[0].table }, project) : null;
    if (wrong) toast(`${count ? `${count}. ` : ""}${wrong.message}`, true, at);
    else if (stopped) toast(count ? `Stopped. ${count}.` : `Cancelled: Add ${files[0].label}.`, false, at);
    else toast(added.length > 1 ? (replaced ? `${outcome(added, replaced)}.` : `${added.length} tables were added.`) : `${replaced ? "Replaced" : "Added"} ${added[0].table}.${old(added) ? ` ${old(added)}` : ""}`, false, at);
    for (const f of files) if (!f.done) forget(f);
    if (catalog) forget({ view: {}, source: catalog.source });
    if (added.length && app.id === project) !names.length && location.hash === here ? app.reload() : app.menu();
  }

  // ---- what next

  /** The tables that were made from replaced ones and still hold the old rows. */
  const old = (added) => {
    const tables = [...new Set(added.flatMap((r) => r.now_outdated ?? []))].filter((t) => !added.some((r) => r.table === t));
    return tables.length ? `Now out of date: ${joined(tables)}. ${tables.length === 1 ? "It still holds" : "They still hold"} the old rows until you update ${tables.length === 1 ? "it" : "them"} on the Data page.` : "";
  };
  function leave(page, query) {
    leaving = true;
    box.close();
    app.go(page, query);
  }
  const outcome = (added, replaced) => [added.length > replaced && `${plural(added.length - replaced, "table")} added`, replaced > 0 && `${plural(replaced, "table")} replaced`].filter(Boolean).join(", ");
  function finished(added, replaced) {
    const alike = [...grouped(added, columnsOf).values()].filter((group) => group.length > 1).map((group) => group.map((r) => r.table));
    const only = added.length === 2 ? "Both files have" : "All files have";
    box.setAttribute("aria-label", outcome(added, replaced));
    const title = h("h2", { tabindex: -1 }, outcome(added, replaced));
    box.replaceChildren(...[title, old(added) && notice("warn", old(added))].filter(Boolean),
      h("ul", { class: "files" }, added.map((r) => h("li", null, button(`${r.table}, ${plural(r.rows, "row")}`, () => leave("data", { table: r.table }))))),
      ...alike.map((group) => h("div", { class: "form" }, h("p", null, `${group.length === added.length ? only : `${joined(group)} have`} the same columns, so they can become one table. The tables you added stay as they are.`),
        h("div", { class: "row" }, button("Put them under each other…", () => leave("data", { view: "combine", under: group.join(",") }), "main")))),
      ...(alike.length ? [] : [h("p", null, "The files have different columns. To bring them together, match them on a column they share."), h("div", { class: "row" }, button("Combine tables…", () => leave("data", { view: "combine" })))]),
      h("div", { class: "actions" }, button("Close", () => box.close())));
    title.focus();
  }

  const what = h("fieldset", { class: "form" }, folder.node, note, together.node, rows, names.length > 0 && field("Types and uses", like, "For next month's file or rows to predict, reuse a table you already set up."));
  let box = null;
  box = dialog("Add data", form("Add table", addAll, what), [closer()]).box;
  box.classList.add("large");
  // Two ways in: files, or a database. What was chosen in one stays while somebody looks at the other.
  const files_ = box.querySelector("form"), remote = databases(app, { gone: () => !box.open, done: (result) => {
    const told = result.replaced != null ? `Replaced ${result.table}, ${plural(result.rows, "row")}.` : `Added ${result.table}, ${plural(result.rows, "row")}.`;
    if (!box.open) return away([result], false, null, "", result.replaced != null ? 1 : 0);
    toast([told, old([result])].filter(Boolean).join(" "));
    return leave("data", { table: result.table });
  } });
  const sides = [["file", "A file"], ["database", "A database"]].map(([key, words]) => button(words, () => way(key), "", { value: key }));
  const way = (key) => {
    for (const b of sides) b.setAttribute("aria-pressed", String(b.value === key));
    files_.hidden = key !== "file";
    remote.node.hidden = key === "file";
    if (key !== "file") remote.open();
  };
  files_.before(h("div", { class: "switch", role: "group", "aria-label": "Where the data is" }, sides), remote.node);
  app.closeAdd = () => box.close();
  way(from);
  if (last && last.root in app.info.roots) folder.open(last.root, last.path);
  // Anywhere in the dialog, because a browser opens a file that is dropped beside the marked area.
  box.addEventListener("dragover", (e) => {
    e.preventDefault();
    folder.node.classList.toggle("over", !running);
  });
  box.addEventListener("dragleave", () => folder.node.classList.remove("over"));
  box.addEventListener("drop", (e) => {
    e.preventDefault();
    folder.node.classList.remove("over");
    addFiles([...e.dataTransfer.files]);
  });
  box.addEventListener("close", () => {
    if (!running && catalog) forget({ view: {}, source: catalog.source });
    if (!running) for (const f of files) if (!f.done) forget(f);
    if (running || leaving || !results.length || location.hash !== here) return;
    files.every((f) => f.done) ? app.go("data", { table: results[0].result.table }) : app.reload();
  });
  if (first) add(`${first.root}:${first.file}`, first, first.file.split("/").at(-1), null);
  draw();
}

/** Where files came from last, so that the next visit begins there: null for this computer, or { root, path }. */
let before = null;

/**
 * Two ways to files, like in the file window of an operating system: the places at the left, what is in them at the right.
 * `own` is the part for files of this computer. `chosen` is the list of the dialog; with `one`, a single file is wanted.
 */
export function places(app, own, chosen) {
  const roots = Object.entries(app.info.roots), side = h("ul"), list = h("ul", { class: "entries" }), path = h("ol", { class: "crumbs" });
  const search = input("", { type: "search", placeholder: "Search in this folder", "aria-label": "Search in this folder", oninput: () => entries() });
  const foot = h("div", { class: "row" }), folder = h("div", { class: "folder-view", hidden: true }, h("nav", { "aria-label": "Path" }, path), search, list, foot);
  let shown = null, asked = 0, all = false;

  const place = (name, words, more, here, act) => h("li", null, button([icon(name, 20), h("span", null, words, more && h("small", null, more))], act, "", { "aria-current": here ? "true" : null }));
  const sides = (root) => side.replaceChildren(place("upload", "Drop or choose", "Up to 4 GB each", root === null, () => show(null)), h("li", null, h("small", null, "Folders, for files of any size")),
    ...roots.map(([name]) => place("folder", name, null, root === name, () => open(name, ""))),
    h("li", null, h("small", null, "To see another folder here, start the app with ", h("code", null, "--root FOLDER"), ".")));
  /** This computer (null), or the folder that was read last. */
  function show(root) {
    own.hidden = root !== null;
    folder.hidden = root === null;
    if (root === null) {
      asked += 1; // a folder that is still being read must not take the place
      before = null;
    }
    sides(root);
  }

  const inside = (name) => (shown.path ? `${shown.path}/${name}` : name);
  const about = (e) => (e.files ? plural(e.files, "data file") : e.data ? "Data in its folders" : e.data === false ? "No data files" : "");
  function folderRow(e) {
    return h("li", null, button([icon("folder", 20), h("span", null, e.name), h("small", null, about(e)), icon("next", 16)], () => open(shown.root, inside(e.name)), "entry", { value: inside(e.name) }));
  }
  function fileRow(e) {
    const at = inside(e.name), file = chosen.find(shown.root, at), kind = e.name.split(".").at(-1).toLowerCase();
    const box = checkbox(Boolean(file), { value: at, disabled: Boolean(file?.done), onchange: () => (box.checked ? chosen.add(shown.root, [[at, e]]) : chosen.remove(chosen.find(shown.root, at))) });
    return h("li", null, h("label", { class: "entry" }, box, icon(iconOf(kind), 20), h("span", null, e.name), h("small", null, file?.done ? "Added" : new Date(e.changed).toLocaleDateString([], { dateStyle: "medium" })), h("small", null, size(e.bytes))));
  }
  function entries() {
    const wanted = search.value.trim().toLowerCase(), found = shown.entries.filter((e) => e.name.toLowerCase().includes(wanted));
    const files = found.filter((e) => !e.folder), folders = found.filter((e) => e.folder);
    // Folders that certainly hold nothing are put away, unless somebody looks for one by its name.
    const bare = wanted || all ? [] : folders.filter((e) => e.data === false), rest = folders.filter((e) => !bare.includes(e));
    const scrolled = list.scrollTop, focused = list.contains(document.activeElement) ? document.activeElement.value : null;
    list.replaceChildren(...rest.map(folderRow), ...files.map(fileRow),
      ...(rest.length + files.length ? [] : [h("li", { class: "nothing" }, wanted ? "Nothing here has this name." : "No data files here. The app reads CSV, TSV, Excel, JSON, Parquet, SQLite, DuckDB, SAS, SPSS and Stata files.")]));
    list.scrollTop = scrolled;
    if (focused) [...list.querySelectorAll("button, input")].find((n) => n.value === focused)?.focus();
    const open_ = files.map((e) => [inside(e.name), e]).filter(([at]) => !chosen.find(shown.root, at));
    foot.replaceChildren(...[
      !chosen.one && files.length > 1 && open_.length > 0 && button(open_.length < files.length ? `Choose the other ${plural(open_.length, "file")}` : `Choose all ${num(open_.length)} files${wanted ? " found" : " here"}`, () => chosen.add(shown.root, open_), "text"),
      ...(chosen.one ? [] : ofOneKind(files)).map(([kind, some]) => button(`Use ${ofOneKind(files).length > 1 ? `the ${kind} files of ` : ""}this folder as one table`, () => chosen.whole(shown.root, shown.path, shown.path.split("/").at(-1), some.map((e) => [inside(e.name), e]), kind), "text")),
      bare.length > 0 && button(`Show ${plural(bare.length, "folder")} without data files`, () => {
        all = true;
        entries();
        list.querySelector(".entry")?.focus();
      }, "text"),
      shown.total > shown.entries.length && h("small", null, `Only the first ${num(shown.entries.length)} of ${num(shown.total)} are shown.`),
    ].filter(Boolean));
  }
  /** Kinds of files that this folder has several of, so that they could be one table. */
  const ofOneKind = (files) => (search.value.trim() ? [] : [...grouped(files, (e) => e.name.split(".").at(-1).toLowerCase())].filter(([, some]) => some.length > 1));
  function draw() {
    if (!shown) return;
    const steps = shown.path ? shown.path.split("/") : [];
    path.replaceChildren(...[shown.root, ...steps].map((name, i) => h("li", null, i === steps.length ? h("b", { "aria-current": "location" }, name) : button(name, () => open(shown.root, steps.slice(0, i).join("/")), "text"))));
    search.hidden = shown.entries.length < 12;
    entries();
  }
  async function open(root, at) {
    const mine = (asked += 1), held = folder.contains(document.activeElement), from = shown;
    const slow = setTimeout(() => folder.setAttribute("aria-busy", "true"), 300);
    try {
      const read = await get(`files?root=${url(root)}&path=${url(at)}`);
      if (mine !== asked) return;
      shown = before = { ...read, root, path: at };
      search.value = "";
      all = false;
      show(root);
      draw();
      list.scrollTop = 0;
      // The keyboard goes on in the new folder, or on the way back at the folder that it came from.
      const rows = [...list.querySelectorAll(".entry")];
      if (held) (rows.find((n) => from.root === root && n.value && `${from.path}/`.startsWith(`${n.value}/`)) ?? rows[0] ?? path.querySelector("button"))?.focus();
      tell(`${at.split("/").at(-1) || root}: ${plural(shown.entries.filter((e) => e.folder).length, "folder")}, ${plural(shown.entries.filter((e) => !e.folder).length, "file")}.`);
    } catch (error) {
      if (mine !== asked) return;
      shown = before = null;
      show(root);
      path.replaceChildren(h("li", null, h("b", null, root)));
      search.hidden = true;
      list.replaceChildren(h("li", { class: "nothing" }, problem(error)));
      foot.replaceChildren(at ? button(`Open ${root}`, () => open(root, ""), "text") : "");
    } finally {
      clearTimeout(slow);
      if (mine === asked) folder.removeAttribute("aria-busy");
    }
  }
  // Up and down move from line to line, as in every list of files.
  list.addEventListener("keydown", (e) => {
    const rows = [...list.querySelectorAll("button.entry, .entry input:enabled")], now = rows.indexOf(document.activeElement);
    const next = { ArrowDown: now + 1, ArrowUp: now - 1, Home: 0, End: rows.length - 1 }[e.key];
    if (next == null || now < 0) return;
    e.preventDefault();
    rows[Math.max(0, Math.min(rows.length - 1, next))].focus();
  });

  show(null);
  own.hidden = false;
  return { node: h("div", { class: "places" }, h("nav", { "aria-label": "Where the files are" }, side), h("div", { class: "place" }, own, folder)), draw: () => !folder.hidden && shown && entries(), open };
}
