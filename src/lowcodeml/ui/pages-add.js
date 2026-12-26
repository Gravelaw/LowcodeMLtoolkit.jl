// Adding data: choose one or several files, name the tables, and import them one after another.
import { ApiError, blame, button, checkbox, closer, dialog, field, fold, form, grouped, get, h, input, notice, num, plural, problem, select, size, start, tell, tick, toast, upload, url } from "./core.js";

const KINDS = ".csv,.tsv,.txt,.xlsx,.xls,.xlsm,.xlsb,.ods,.json,.jsonl,.ndjson,.parquet,.sqlite,.sqlite3,.db,.duckdb,.ddb".split(",");
const usable = (label) => KINDS.some((kind) => label.toLowerCase().endsWith(kind));
const joined = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
const columnsOf = (result) => result.columns.map((c) => c.toLowerCase()).sort().join("\n");

export function addData(app) {
  const project = app.id, here = location.hash, names = Object.keys(app.view.tables);
  const like = select([["", "Work it out from the file"], ...names.map((n) => [n, `Same as "${n}"`])], "");
  const sheet = input(""), header = input(1, { type: "number", min: 1 }), sql = h("textarea", { rows: 2, class: "mono" });
  let files = [], running = false, leaving = false;

  // ---- choosing

  /** A table name made from the file name. Two files never get the same one. */
  function nameFor(label) {
    const wanted = label.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9 _-]+/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 64) || "table";
    const taken = new Set(files.map((f) => f.name.value.trim().toLowerCase()));
    let name = wanted;
    for (let i = 2; taken.has(name.toLowerCase()); i++) name = `${wanted.slice(0, 60)}_${i}`;
    return name;
  }
  function add(key, source, label, bytes) {
    if (files.some((f) => f.key === key)) return;
    const name = input(nameFor(label), { maxlength: 64, required: true, "aria-label": `Table name for ${label}`, oninput: () => hint(file) });
    const file = { key, source, label, bytes, name, hint: h("small"), said: h("div", { class: "wide" }) };
    files.push(file);
  }
  function addFiles(chosen) {
    if (running) return;
    const wrong = [...chosen].filter((f) => !usable(f.name)).map((f) => f.name);
    for (const f of chosen) if (usable(f.name)) add(`${f.name}/${f.size}/${f.lastModified}`, { upload: f }, f.name, f.size);
    note.replaceChildren(...(wrong.length ? [notice("warn", `Left out: ${joined(wrong)}. Use CSV, TSV, Excel, JSON, Parquet, SQLite or DuckDB files. For a folder, open it and choose the files in it.`)] : []));
    if (!wrong.length) tell(`${plural(files.length, "file")} chosen: ${joined(files.map((f) => f.label))}.`);
    draw();
  }
  const remove = (file) => {
    files = files.filter((f) => f !== file);
    draw();
  };
  const hint = (file) => {
    const wanted = file.name.value.trim(), old = !file.done && names.includes(wanted) ? app.view.tables[wanted] : null;
    file.replaces = old?.original.rows;
    file.hint.className = old ? "warn" : "";
    file.hint.replaceChildren(...(old ? [`Replaces the ${plural(old.original.rows, "row")} of ${wanted}. Its fixes, types and uses stay. `, button("Keep both", () => {
      let free = 2;
      while (names.includes(`${wanted}_${free}`) || files.some((f) => f.name.value.trim() === `${wanted}_${free}`)) free += 1;
      file.name.value = `${wanted}_${free}`;
      hint(file);
      file.name.focus();
    }, "text", { "aria-label": `Keep both ${wanted} and ${file.label}` })] : []));
    label();
  };
  /** The button says what it will do. */
  const label = () => {
    const go = box?.querySelector(".go > .main"), open = files.filter((f) => !f.done), old = open.filter((f) => f.replaces != null);
    if (go) go.textContent = open.length > 1 ? `Import ${open.length} files${old.length ? `, replace ${plural(old.length, "table")}` : ""}` : old.length ? `Replace ${old[0].name.value.trim()}` : "Import";
  };

  const rows = h("ul", { class: "adding", "aria-label": "Chosen files" });
  const note = h("div", { role: "status" });
  function draw() {
    rows.hidden = !files.length;
    rows.replaceChildren(h("li", { "aria-hidden": "true" }, h("small", null, "File"), h("small", null, "Table name")), ...files.map((f) => {
      hint(f);
      return h("li", null, h("span", null, f.label, h("small", null, f.done ? (f.old != null ? `Replaced, ${plural(f.done.rows, "row")} instead of ${num(f.old)}` : `Added, ${plural(f.done.rows, "row")}`) : size(f.bytes))),
        f.done ? h("span", null, f.done.table) : h("div", null, f.name, f.hint), !f.done && button("Remove", () => remove(f), "text", { "aria-label": `Remove ${f.label}` }), f.said);
    }));
    label();
    folder.draw();
  }

  const picker = h("input", { type: "file", multiple: true, hidden: true, accept: KINDS.join(","), "aria-label": "Choose files", onchange: () => {
    addFiles([...picker.files]);
    picker.value = ""; // the list below says what is chosen, and the same file can be chosen again
  } });
  const folder = browser(app, {
    find: (root, path) => files.find((f) => f.key === `${root}:${path}`),
    add: (root, entries) => {
      for (const [path, e] of entries) add(`${root}:${path}`, { root, file: path }, e.name, e.bytes);
      draw();
    },
    remove,
  });
  const drop = h("div", { class: "drop form" }, h("p", null, "Drop one or more files here, or choose them. Each file becomes a table."), h("div", { class: "row" }, button("Choose files…", () => picker.click()), picker),
    fold("Open from an approved folder (best for large files)", folder.node));

  // ---- importing

  /** Upload if needed, then import. Resolves with undefined when it was cancelled. */
  async function bring(file, params, say, place) {
    if (file.source.upload instanceof Blob) {
      const sent = await upload(project, file.source.upload, (text, ...more) => say(place ? `${place}: ${text}` : text, ...more));
      if (!sent) return undefined;
      file.source = { upload: sent.upload };
    }
    const told = { ...params, name: file.name.value, header_row: Number(file.header?.value ?? header.value) || 1, ...file.source };
    const { result } = await start(project, "import", told, `Import ${file.name.value}`, (text, ...more) => say(place ? `${place}, ${file.label}: ${text}` : text, ...more));
    return result;
  }
  function failed(file, error) {
    if (error.code === "title_rows" && !file.header) file.header = input(1, { type: "number", min: 1 });
    if (file.header) file.header.value = error.details?.[0]?.header_row ?? file.header.value;
    file.said.replaceChildren(...[problem(error), file.header && field(`Row with the column names in ${file.label}`, file.header)].filter(Boolean));
  }
  async function importAll(say) {
    const open = files.filter((f) => !f.done);
    if (!open.length) throw new ApiError({ title: "Choose a file first." });
    const wanted = files.map((f) => (f.done?.table ?? f.name.value).trim().toLowerCase());
    const twice = wanted.find((n, i) => wanted.indexOf(n) !== i);
    if (twice) throw Object.assign(new ApiError({ title: `Two files have the table name "${twice}". Give each its own name.` }), { control: files.findLast((f) => f.name.value.trim().toLowerCase() === twice).name });
    const params = { like: like.value || null, sheet: sheet.value || null, sql: sql.value.trim() || null };
    const stay = (event) => event.preventDefault(); // the files that wait are only known to this page
    if (open.length > 1) addEventListener("beforeunload", stay);
    running = what.disabled = true;
    note.replaceChildren();
    let stopped = false, wrong = null;
    try {
      for (const [i, file] of open.entries()) {
        file.said.replaceChildren();
        try {
          const result = await bring(file, params, say, open.length > 1 && `File ${i + 1} of ${open.length}`);
          if (!result) {
            stopped = true;
            break;
          }
          file.old = file.replaces;
          file.done = result;
          if (files.length > 1 && app.id === project) app.menu().catch(() => {}); // the import went well, whatever the menu shows
        } catch (error) {
          wrong ??= error;
          failed(file, error);
          if (error.code === "offline") break;
        }
        draw();
      }
    } finally {
      removeEventListener("beforeunload", stay);
      running = what.disabled = false;
      draw();
      files.find((f) => !f.done && f.said.childElementCount)?.said.scrollIntoView({ block: "nearest" });
    }
    const added = files.filter((f) => f.done).map((f) => f.done), replaced = files.filter((f) => f.done && f.old != null).length;
    const count = `${added.length} of ${files.length} files ${added.length === 1 ? "was" : "were"} added`;
    if (!box.open) return away(added, stopped, wrong, count, replaced);
    if (stopped) {
      if (files.length > 1) note.replaceChildren(h("p", null, `Stopped. ${count}.`));
    } else if (wrong) throw files.length > 1 ? new ApiError({ title: `${count}. The reason is below each file that is missing. Fix it or remove the file, then import again.` }) : hushed();
    else if (added.length > 1) finished(added, replaced);
    else {
      if (old(added)) toast(`Replaced ${added[0].table}. ${old(added)}`);
      leave("data", { table: added[0].table });
    }
  }
  /** One file that failed says so in its own line. */
  const hushed = () => new ApiError({ title: "The file was not added. The reason is below its name." });

  /** The dialog was closed in the meantime: say how it ended, and do not take the person away from their work. */
  function away(added, stopped, wrong, count, replaced) {
    const at = added.length ? app.address("data", { table: added[0].table }, project) : null;
    if (wrong) toast(`${files.length > 1 ? `${count}. ` : ""}${wrong.message}`, true, at);
    else if (stopped) toast(files.length > 1 ? `Stopped. ${count}.` : `Cancelled: Import ${files[0].label}.`, false, at);
    else toast(added.length > 1 ? (replaced ? `${outcome(added, replaced)}.` : `${added.length} files were added.`) : `${replaced ? "Replaced" : "Added"} ${added[0].table}.${old(added) ? ` ${old(added)}` : ""}`, false, at);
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

  const options = fold("File options", h("small", null, "These hold for every file you import here."), field("Excel sheet", sheet, "Empty means the first sheet."), field("Row with the column names", header, "Raise this when there are title rows above the table."), field("SQL query (SQLite and DuckDB files only)", sql, "Needed when the file holds more than one table. For other files, import them first and then use Query with SQL."));
  const what = h("fieldset", { class: "form" }, drop, note, rows, names.length > 0 && field("Types and uses", like, "For next month's file or rows to predict, reuse a table you already set up."), options);
  let box = null;
  box = dialog("Add data", form("Import", importAll, what), [closer()]).box;
  // Anywhere in the dialog, because a browser opens a file that is dropped beside the marked area.
  box.addEventListener("dragover", (e) => {
    e.preventDefault();
    drop.classList.toggle("over", !running);
  });
  box.addEventListener("dragleave", () => drop.classList.remove("over"));
  box.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    addFiles([...e.dataTransfer.files]);
  });
  box.addEventListener("close", () => {
    const added = files.filter((f) => f.done);
    if (running || leaving || !added.length || location.hash !== here) return;
    files.every((f) => f.done) ? app.go("data", { table: added[0].done.table }) : app.reload();
  });
  draw();
}

/** The approved folders, with a tick for each file. `chosen` is the list of the dialog. */
function browser(app, chosen) {
  const node = h("div", { class: "form" });
  let shown = null;
  function draw() {
    if (!shown) return;
    const { root, path, entries } = shown, inside = (n) => (path ? `${path}/${n}` : n);
    const here = entries.filter((e) => !e.folder).map((e) => [inside(e.name), e]);
    const scrolled = node.querySelector("ul")?.scrollTop ?? 0, focused = node.contains(document.activeElement) ? document.activeElement.value : null;
    node.replaceChildren(...[field("Folder", select(Object.keys(app.info.roots), root, (r) => open(r, ""))), h("small", null, `/${path}`),
      h("ul", { class: "files" }, path && h("li", null, button("↑ Up", () => open(root, path.split("/").slice(0, -1).join("/")))),
        entries.filter((e) => e.folder).map((e) => h("li", null, button(`▸ ${e.name}`, () => open(root, inside(e.name))))),
        here.map(([at, e]) => {
          const file = chosen.find(root, at);
          return h("li", null, tick(`${e.name}, ${size(e.bytes)}`, checkbox(Boolean(file), { value: at, disabled: Boolean(file?.done), onchange: (event) => (event.target.checked ? chosen.add(root, [[at, e]]) : chosen.remove(chosen.find(root, at))) })));
        }),
        !entries.length && h("li", null, "No data files here.")),
      here.length > 1 && button(`Choose all ${num(here.length)} files here`, () => chosen.add(root, here), "text")].filter(Boolean));
    node.querySelector("ul").scrollTop = scrolled;
    if (focused) [...node.querySelectorAll("input")].find((i) => i.value === focused)?.focus();
  }
  async function open(root, path) {
    try {
      shown = { ...(await get(`files?root=${url(root)}&path=${url(path)}`)), root, path };
      draw();
    } catch (error) {
      node.replaceChildren(problem(error));
    }
  }
  open(Object.keys(app.info.roots)[0], "");
  return { node, draw };
}
