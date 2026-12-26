// Names for codes: "Phase III" where the table holds 3. Charts and tables say the name, every calculation keeps the code.
import { button, checkbox, closer, dialog, field, form, h, input, list, namesRows, notice, plural, select, table, tick, toast, upload } from "./core.js";
import { openClean } from "./pages-quality.js";

/** The names of a column, from code to name, or undefined. */
export const namesOf = (app, name, column) => app.view.codes?.[name]?.[column]?.names;

/** What a column says about itself, such as the question of a survey, or undefined. */
export const titleOf = (app, name, column) => app.view.codes?.[name]?.[column]?.title || app.view.titles?.[name]?.[column] || undefined;
/** The same as small words below the name of a column. */
export const saidOf = (app, name, column) => ((title) => title && h("small", { class: "said", title }, title))(titleOf(app, name, column));

/** Whether a column can hold codes. `f` are its facts. The server has the last word. */
export const mayName = (app, name, f) => (namesOf(app, name, f.name) || (f.unique > 1 && f.unique <= 200 && f.type !== "number")) && ["integer", "category", "text"].includes(f.type) && app.view.tables[name].roles[f.name] !== "id" && !namesRows(f.name);

/** "1 First", "1, First", "1 = First" and a tab between them all mean the same. A line that is no code of the list is said. */
function pasted(text, codes) {
  const out = new Map(), odd = [];
  for (const line of text.split("\n").map((l) => l.trim()).filter(Boolean)) {
    const code = [...codes].sort((a, b) => b.length - a.length).find((c) => line.startsWith(c) && /^\s*[\s,;:=|]/.test(line.slice(c.length)));
    const said = code === undefined ? "" : line.slice(code.length).replace(/^[\s,;:=|]+/, "").trim();
    said ? out.set(code, said) : odd.push(line);
  }
  return { out, odd };
}

/** The dialog that names the codes of one column. `done` runs after saving. */
export async function openNames(app, name, column, done = () => app.reload()) {
  const r = await app.act("codes", { table: name, column });
  const title = input(r.title, { maxlength: 200 }), boxes = new Map(r.codes.map((c) => [c.code, input(c.name, { "aria-label": `Name of ${c.code}`, maxlength: 200 })]));
  let kind = r.kind;
  const also = r.alike.map((c) => [c, checkbox()]);
  const list_ = h("textarea", { rows: 4, spellcheck: "false" }), said = h("small", { role: "status" });
  const take = button("Fill in the names", () => {
    const { out, odd } = pasted(list_.value, [...boxes.keys()]);
    for (const [code, words] of out) boxes.get(code).value = words;
    said.textContent = `${plural(out.size, "name")} filled in.${odd.length ? ` Not understood: ${odd.slice(0, 3).join("; ")}.` : ""}`;
  });
  const save = async () => {
    const names = Object.fromEntries([...boxes].map(([code, box]) => [code, box.value.trim()]).filter(([, words]) => words));
    const some = Object.keys(names).length > 0, given = some ? { names, title: title.value.trim(), kind } : null;
    const columns = [column, ...(some ? also.filter(([, box]) => box.checked).map(([c]) => c) : [])];
    // The other columns have the same codes. Their title is their own.
    await app.act("name_codes", { table: name, names: Object.fromEntries(columns.map((c) => [c, c === column || !given ? given : { names, kind }])), revision: app.view.revision });
    close();
    toast(some ? `Charts and tables now say the names of ${columns.join(", ")}. The numbers stay as they are.` : `${column} has no names any more.`);
    await done();
  };
  const rows = r.codes.map((c) => ({ ...c, box: boxes.get(c.code) }));
  const { close } = dialog(`Names for the codes of ${column}`, form("Save", save,
    table([{ key: "code", label: "Code", head: true }, { key: "rows", label: "Rows", num: true, render: (c) => c.rows.toLocaleString("en-US") }, { key: "box", label: "Name", render: (c) => c.box }], rows, { label: `Codes of ${column}` }),
    h("details", null, h("summary", null, "Paste a list"), h("div", { class: "folded" }, field("One code with its name in each line", list_, "Such as: 3, Phase III"), h("div", { class: "row" }, take, said))),
    field("Title of the column", title, "What the column is called in full. It may stay empty."),
    field("What the codes are", select(Object.entries(r.kinds), kind, (k) => (kind = k))),
    also.length > 0 && h("fieldset", null, h("legend", null, "Other columns with the same codes"), also.map(([c, box]) => tick(c, box)))),
  [closer("Cancel"), () => button("A code means blank", () => { close(); openClean(app, name, [column]); }, "text")]);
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
      key ? h("p", null, `${plural(Object.keys(r.named).length, "column")} will get names: ${Object.keys(r.named).slice(0, 8).join(", ")}${Object.keys(r.named).length > 8 ? " and more" : ""}.`) : h("p", null, "Nothing in this file fits the table.")].filter(Boolean));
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
