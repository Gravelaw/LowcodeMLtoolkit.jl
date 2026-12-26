// Adding data: choose one or several files, name the tables, and import them one after another.
import { ApiError, blame, button, checkbox, closer, dialog, field, fold, form, fitting, grouped, get, h, input, notice, num, plural, problem, select, size, start, table, tell, toast, upload, url } from "./core.js";
import { icon } from "./icons.js";
import { databases } from "./pages-connect.js";

const KINDS = ".csv,.tsv,.txt,.xlsx,.xls,.xlsm,.xlsb,.ods,.json,.jsonl,.ndjson,.parquet,.sqlite,.sqlite3,.db,.duckdb,.ddb".split(",");
const usable = (label) => KINDS.some((kind) => label.toLowerCase().endsWith(kind));
const ICONS = { xlsx: "table", xls: "table", xlsm: "table", xlsb: "table", ods: "table", parquet: "stack", sqlite: "data", sqlite3: "data", db: "data", duckdb: "data", ddb: "data" };
const iconOf = (kind) => ICONS[kind] ?? "sheet";
const joined = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
const columnsOf = (result) => result.columns.map((c) => c.toLowerCase()).sort().join("\n");

export function addData(app, from = "file") {
  const project = app.id, here = location.hash, names = Object.keys(app.view.tables);
  const like = select([["", "Work it out from the file"], ...names.map((n) => [n, `Same as "${n}"`])], "", () => files.forEach(again));
  const sheet = input(""), header = input("", { type: "number", min: 0, placeholder: "1" }), sql = h("textarea", { rows: 2, class: "mono" });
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
    const name = input(nameFor(label), { maxlength: 64, required: true, "aria-label": `Table name for ${label}`, oninput: () => {
      again(file);
      hint(file);
    } });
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
  /** Another table to compare with: what was asked about the old one no longer counts. */
  const again = (file) => {
    if (file.fits) file.said.replaceChildren();
    file.fits = null;
  };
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
      return h("li", null, h("span", { class: "file" }, icon(iconOf(f.label.split(".").at(-1).toLowerCase()), 20), h("span", null, f.label), h("small", null, f.done ? (f.old != null ? `Replaced, ${plural(f.done.rows, "row")} instead of ${num(f.old)}` : `Added, ${plural(f.done.rows, "row")}`) : size(f.bytes))),
        f.done ? h("span", null, f.done.table) : h("div", null, f.name, f.hint), !f.done && button("Remove", () => remove(f), "text", { "aria-label": `Remove ${f.label}` }), f.said);
    }));
    label();
    folder.draw();
  }

  const picker = h("input", { type: "file", multiple: true, hidden: true, accept: KINDS.join(","), "aria-label": "Choose files", onchange: () => {
    addFiles([...picker.files]);
    picker.value = ""; // the list below says what is chosen, and the same file can be chosen again
  } });
  const drop = h("div", { class: "drop" }, icon("upload", 36), h("b", null, "Drop files here"), button("Choose files…", () => picker.click()), picker, h("small", null, "CSV, TSV, Excel, Parquet, SQLite or DuckDB. Each file becomes a table."));
  const last = before; // opening the dialog begins at the files of this computer and forgets it
  const folder = places(app, drop, {
    find: (root, path) => files.find((f) => f.key === `${root}:${path}`),
    add: (root, entries) => {
      for (const [path, e] of entries) add(`${root}:${path}`, { root, file: path }, e.name, e.bytes);
      draw();
    },
    remove,
  });

  // ---- importing

  /** The row with the names as somebody set it. Null: nobody did, so the import asks when the first row looks like data. */
  const rowOf = (file) => ((said) => (said === "" ? null : Number(said)))(file.header?.value ?? header.value);
  /** Upload if needed, then import. Resolves with undefined when it was cancelled. */
  async function bring(file, params, say, place) {
    if (file.source.upload instanceof Blob) {
      const sent = await upload(project, file.source.upload, (text, ...more) => say(place ? `${place}: ${text}` : text, ...more));
      if (!sent) return undefined;
      file.source = { upload: sent.upload };
    }
    const told = { ...params, name: file.name.value, header_row: rowOf(file), short_lines: file.short?.value ?? null, long_lines: file.long?.value ?? null, ask_header: !file.header, ...file.fits?.read(), ...file.source };
    const { result } = await start(project, "import", told, `Import ${file.name.value}`, (text, ...more) => say(place ? `${place}, ${file.label}: ${text}` : text, ...more));
    return result;
  }
  function failed(file, error) {
    file.asks = ["names_or_data", "short_lines", "long_lines"].includes(error.code);
    file.fits = error.code === "misfits" ? fitting(error) : null;
    if (file.fits) {
      file.said.replaceChildren(h("div", { class: "form" }, notice("warn", `${file.label} does not fit ${like.value || file.name.value.trim()}. Nothing was imported yet. Choose what happens to these values, then import it again.`), file.fits.node));
      return file.fits.node.querySelector("select").focus({ preventScroll: true });
    }
    if (error.code === "title_rows") return askHeader(file, error.details);
    const [asked] = error.details ?? [], them = asked?.lines === 1 ? "this line" : `these ${num(asked?.lines ?? 0)} lines`;
    if (error.code === "names_or_data") file.header = select([["0", "No, they are the first row of data"], ["1", "Yes, these are the names"]]);
    if (error.code === "short_lines") file.short = select([["leave_out", `Leave out ${them}`], ["keep", `Read ${them}, with blanks at the end`]]);
    if (error.code === "long_lines") file.long = select([["leave_out", `Leave out ${them}`]]);
    error.message = error.message.replace(/ \((?:short|long)_lines = \w+\)/g, ""); // the choice is a field below
    const named = file.header?.tagName === "SELECT" ? "Are these the names of the columns?" : `Row with the column names in ${file.label}`;
    file.said.replaceChildren(...[problem(error), file.header && field(named, file.header), file.short && field("Lines with fewer values than names", file.short), file.long && field("Lines with too many values", file.long), file.asks && h("small", null, "Then import again.")].filter(Boolean));
    return undefined;
  }
  /** The names seem to stand further down: the first rows to look at, and one press for the row that looks right. */
  function askHeader(file, [{ header_row: likely }, ...seen]) {
    const wide = Math.max(...seen.map((r) => r.cells.length)), title = `First rows of ${file.label}`;
    const cells = Array.from({ length: wide }, (_, i) => ({ key: `${i}`, label: `${i + 1}`, render: (r) => r.cells[i] ?? "" }));
    file.header = input(likely, { type: "number", min: 1 });
    const yes = button(`Yes, import from row ${likely}`, () => {
      file.header.value = likely;
      box.querySelector(".go > .main").click();
    });
    file.asks = true;
    file.said.replaceChildren(h("div", { class: "form" }, notice("warn", `Are the names in row ${likely}? ${file.label} seems to begin with a title. Nothing was imported yet.`),
      table([{ key: "row", label: "Row" }, ...cells], seen, { label: title, picked: (r) => r.row === likely }), h("div", { class: "row" }, yes), field(`Row with the column names in ${file.label}`, file.header, "Or type another row, then import again.")));
    return yes.focus({ preventScroll: true });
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
        try {
          const result = await bring(file, params, say, open.length > 1 && `File ${i + 1} of ${open.length}`);
          if (!result) {
            stopped = true;
            break;
          }
          file.said.replaceChildren();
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
    } else if (wrong && files.length === 1 && (files[0].fits || files[0].asks)) return; // the question stands below the file
    else if (wrong) throw files.length > 1 ? new ApiError({ title: `${count}. The reason is below each file that is missing. Fix it or remove the file, then import again.` }) : hushed();
    else if (added.length > 1) finished(added, replaced);
    else {
      if (old(added)) toast(`Replaced ${added[0].table}. ${old(added)}`);
      else if (added[0].compared?.says.length) toast(`Added ${added[0].table}. ${plural(added[0].compared.says.length, "difference")} from ${added[0].compared.with}, listed under File.`);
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

  const options = fold("File options", h("small", null, "These hold for every file you import here."), field("Excel sheet", sheet, "Empty means the first sheet."), field("Row with the column names", header, "Raise this when there are title rows above the table. 0 means that the file has no names."), field("SQL query (SQLite and DuckDB files only)", sql, "Needed when the file holds more than one table. For other files, import them first and then use Query with SQL."));
  const what = h("fieldset", { class: "form" }, folder.node, note, rows, names.length > 0 && field("Types and uses", like, "For next month's file or rows to predict, reuse a table you already set up."), options);
  let box = null;
  box = dialog("Add data", form("Import", importAll, what), [closer()]).box;
  box.classList.add("large");
  // Two ways in: files, or a database. What was chosen in one stays while somebody looks at the other.
  const files_ = box.querySelector("form"), remote = databases(app, { gone: () => !box.open, done: (result) => {
    const told = result.replaced != null ? `Replaced ${result.table}, ${plural(result.rows, "row")}.` : `Added ${result.table}, ${plural(result.rows, "row")}.`;
    if (!box.open) return away([result], false, null, "", result.replaced != null ? 1 : 0);
    toast([told, old([result])].filter(Boolean).join(" "));
    return leave("data", { table: result.table });
  } });
  const ways = [["file", "A file"], ["database", "A database"]].map(([key, words]) => button(words, () => way(key), "", { value: key }));
  const way = (key) => {
    for (const b of ways) b.setAttribute("aria-pressed", String(b.value === key));
    files_.hidden = key !== "file";
    remote.node.hidden = key === "file";
    if (key !== "file") remote.open();
  };
  files_.before(h("div", { class: "switch", role: "group", "aria-label": "Where the data is" }, ways), remote.node);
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
    const added = files.filter((f) => f.done);
    if (running || leaving || !added.length || location.hash !== here) return;
    files.every((f) => f.done) ? app.go("data", { table: added[0].done.table }) : app.reload();
  });
  draw();
}

/** Where files came from last, so that the next visit begins there: null for this computer, or { root, path }. */
let before = null;

/**
 * Two ways to files, like in the file window of an operating system: the places at the left, what is in them at the right.
 * `own` is the part for files of this computer. `chosen` is the list of the dialog.
 */
function places(app, own, chosen) {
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
      ...(rest.length + files.length ? [] : [h("li", { class: "nothing" }, wanted ? "Nothing here has this name." : "No data files here. The app reads CSV, TSV, Excel, JSON, Parquet, SQLite and DuckDB files.")]));
    list.scrollTop = scrolled;
    if (focused) [...list.querySelectorAll("button, input")].find((n) => n.value === focused)?.focus();
    const open_ = files.map((e) => [inside(e.name), e]).filter(([at]) => !chosen.find(shown.root, at));
    foot.replaceChildren(...[
      files.length > 1 && open_.length > 0 && button(open_.length < files.length ? `Choose the other ${plural(open_.length, "file")}` : `Choose all ${num(open_.length)} files${wanted ? " found" : " here"}`, () => chosen.add(shown.root, open_), "text"),
      bare.length > 0 && button(`Show ${plural(bare.length, "folder")} without data files`, () => {
        all = true;
        entries();
        list.querySelector(".entry")?.focus();
      }, "text"),
      shown.total > shown.entries.length && h("small", null, `Only the first ${num(shown.entries.length)} of ${num(shown.total)} are shown.`),
    ].filter(Boolean));
  }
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
