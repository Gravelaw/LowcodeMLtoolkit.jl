// The headings and texts between the results of a report: showing, writing and moving them, and taking in numbers.
import { ApiError, button, byProject, closer, dialog, field, form, get, h, input, menuOf, put, select, tell, toast, url } from "./core.js";

/** Words that were typed and are not saved yet, by box. They outlast a page that is drawn again. */
const typed = byProject(new Map());
export const unsavedWords = () => typed.size > 0;
let saving = Promise.resolve();
/** Resolves when every box that was left is saved. */
export const settled = () => saving;
/**
 * A box whose words are saved when somebody leaves it. `keep(now, before)` is refused when another window saved other
 * words since; then the box keeps what was typed, and leaving it once more puts that in the place of the others.
 */
export function saved(box, key, before, keep) {
  const name = JSON.stringify(key);
  box.value = typed.get(name) ?? before;
  box.addEventListener("input", () => (box.value === before ? typed.delete(name) : typed.set(name, box.value)));
  box.addEventListener("focusout", () => {
    const now = box.value;
    if (!typed.has(name)) return;
    // One after the other: an earlier save that is slow would otherwise undo a later one.
    saving = saving.then(() => keep(now, before)).then(() => {
      before = now;
      if (typed.get(name) === now) typed.delete(name);
      toast("Saved.");
    }, (error) => {
      const theirs = error instanceof ApiError && error.code === "stale" && error.details[0];
      if (theirs) before = theirs.now;
      toast(theirs ? `${error.message} Your words are still in the box. Go to it and leave it again to save them instead.` : error.message, true);
    });
  });
  return box;
}


const INLINE = { bold: (part) => h("b", null, inline(part.bold)), link: (part) => h("a", { href: part.to, target: "_blank", rel: "noreferrer" }, part.link), number: (part) => h("span", { class: "taken", title: part.name }, part.number) };
const inline = (parts) => parts.map((part) => (typeof part === "string" ? (part === "\n" ? h("br") : part) : INLINE[Object.keys(INLINE).find((kind) => kind in part)](part)));
/** A text as the server has read it: paragraphs, lists, bold words, links and the numbers of results. Nothing in it is HTML. */
export const written = (parts) => parts.map((part) => (part.p ? h("p", null, inline(part.p)) : h(part.ul ? "ul" : "ol", null, (part.ul ?? part.ol).map((item) => h("li", null, inline(item))))));

/** What a heading, a text or a result is called on its buttons. */
export const nameOf = (entry) => {
  if (!entry.block) return entry.title;
  const words = entry.plain.replace(/\s+/g, " ");
  return words.length > 40 ? `${words.slice(0, 40).trimEnd()}…` : words;
};

/** A line that something was written before the numbers changed, with a way to say that it is still right. */
export const outdated = (app, still) => h("p", { class: "warn" }, "Written before the last update. ", button("Still right", async () => {
  await still();
  app.reload();
}, "text"));

/** A heading or a text of the report. `tools` move and remove it. */
export function blockPart(app, entry, tools) {
  const box = h("section", { class: `own-${entry.block}`, "aria-label": `${entry.block === "heading" ? "Heading" : "Text"}: ${nameOf(entry)}` });
  const show = () => {
    const edit = button("Change", () => box.replaceChildren(writeForm(app, { entry, done: show })), "text", { "aria-label": `Change ${nameOf(entry)}` });
    const body = entry.block === "heading" ? h(entry.level === 1 ? "h2" : "h3", null, entry.text) : h("div", { class: "written" }, written(entry.parts));
    box.replaceChildren(h("header", null, body, h("div", { class: "tools" }, edit, tools)), ...[
      entry.gone?.length > 0 && h("p", { class: "warn" }, `This text takes in ${entry.gone.length === 1 ? "a number that is" : "numbers that are"} no longer there: ${entry.gone.join("; ")}.`),
      entry.outdated && outdated(app, () => put(`${app.home()}/findings/${url(entry.id)}/block`, { kind: "text", text: entry.text })),
      entry.by_assistant && h("p", null, h("small", null, "Written by an assistant, and marked as such in the file until you change it.")),
    ].filter(Boolean));
  };
  show();
  return box;
}

/** The form for a heading or a text. `entry`: the one to change. Without it a new one is added at the place `at`. */
function writeForm(app, { entry, kind = entry.block, at, done }) {
  const heading = kind === "heading", words = heading ? input(entry?.text ?? "", { required: true, maxlength: 200 }) : h("textarea", { rows: 6, required: true });
  const level = select([["1", "Chapter"], ["2", "Part of a chapter"]], String(entry?.level ?? 1));
  if (!heading) words.value = entry?.text ?? "";
  const node = form(entry ? "Save" : "Add", async () => {
    await put(`${app.home()}/findings/${entry ? url(entry.id) : "new"}/block`, { kind, text: words.value, ...(heading && { level: Number(level.value) }), ...(entry ? { before: entry.text } : { at }) });
    app.reload();
  }, field(heading ? "Heading" : "Text", words, heading ? undefined : "**bold**, lines that begin with - or 1. for lists, and [words](https://…) for links."), heading ? field("Level", level) : h("div", null, button("Insert number…", () => insertNumber(app, words), "", { title: "A number of a result. It changes when the result does." })));
  node.querySelector(".go").append(button("Cancel", done));
  requestAnimationFrame(() => words.focus());
  return node;
}

/** The place between two results where something can be added. */
export function addHere(app, at, after) {
  const box = h("div", { class: "add-here" });
  const write = (kind) => box.replaceChildren(h("section", { class: `own-${kind}` }, writeForm(app, { kind, at, done: show })));
  const show = () => box.replaceChildren(...menuOf("Add…", [button("Heading", () => write("heading")), button("Text", () => write("text")), h("a", { href: app.address("explore") }, "Chart or test")], { class: "text", "aria-label": after ? `Add after ${after}` : "Add at the beginning" }));
  show();
  return box;
}

/** Choose a number of a result, and put its name where the cursor is. */
async function insertNumber(app, box) {
  const from = box.selectionStart, to = box.selectionEnd, results = await get(`${app.home()}/report/numbers`), having = results.filter((r) => r.numbers.length);
  if (!having.length) return toast("No result of this report has a number yet.", true);
  const many = new Map();
  for (const r of having) for (const n of r.numbers) many.set(n.name, (many.get(n.name) ?? 0) + 1);
  const search = input("", { type: "search" }), found = h("div", { class: "numbers-list" });
  const take = (r, n) => {
    // The name alone is easier to read. The number of the result goes along where two have the same name.
    box.setRangeText(`{${many.get(n.name) > 1 ? `${r.ref}: ` : ""}${n.name}}`, from, to, "end");
    box.dispatchEvent(new Event("input", { bubbles: true }));
    close();
    box.focus();
    tell(`Inserted: ${n.name}, now ${n.said}.`);
  };
  const draw = () => {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    const parts = having.map((r) => [r, r.numbers.filter((n) => words.every((w) => `${r.title} ${n.name} ${n.said}`.toLowerCase().includes(w)))]).filter(([, some]) => some.length);
    found.replaceChildren(...(parts.length ? parts.map(([r, some]) => h("div", null, h("h3", null, `${r.ref}. ${r.title}`), h("ul", null, some.slice(0, 40).map((n) => h("li", null, button([h("span", null, n.name), " ", h("b", null, n.said)], () => take(r, n), "option-card")))), some.length > 40 && h("small", null, `${some.length - 40} more. Type a word to find them.`))) : [h("p", null, "No number fits.")]));
  };
  search.addEventListener("input", draw);
  draw();
  const { close } = dialog("Insert number", [h("p", null, "The number follows its result: it changes when you take an update."), field("Find", search), found], [closer("Cancel")]);
  search.focus();
}
