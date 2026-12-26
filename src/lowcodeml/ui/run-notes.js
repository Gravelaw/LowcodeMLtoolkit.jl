// What people write about a run afterwards: a name, a note, tags and a star. notes.py keeps it, apart from the run itself.
import { button, checkbox, closer, dialog, field, form, h, input, tell, tick, toast } from "./core.js";
import { icon } from "./icons.js";

/** Whether every word is somewhere in the number, label, tags or note of a run. Like `found` in notes.py. */
export function fits(run, words) {
  const { note, tags } = run.about, text = [run.id, run.label, run.trained_as, note, ...tags].join("\n").toLowerCase();
  return words.toLowerCase().split(/\s+/).every((w) => text.includes(w));
}

/** The switch that marks a run as a favourite. It changes in place, so nobody loses their spot in the list. */
export function star(app, run, changed = () => {}) {
  const node = button("", async () => {
    run.about = await app.act("note_run", { run: run.id, favourite: !run.about.favourite });
    node.setAttribute("aria-pressed", String(run.about.favourite));
    changed();
  }, "star", { "aria-label": `Favourite: run ${run.id}`, "aria-pressed": String(run.about.favourite) });
  node.append(icon("star", 16));
  return node;
}

/** The tags of a run, as small grey words. */
export const tagsOf = (run) => [...run.about.tags.map((t) => h("span", { class: "tag" }, t)), run.about.hidden && h("span", { class: "tag" }, "hidden")].filter(Boolean);

const byAssistant = (about, part) => about.by_assistant.includes(part);
/** What is written about a run, on its own page. */
export function written(run) {
  const { about } = run, tags = tagsOf(run);
  if (!about.note && !tags.length) return null;
  return h("div", { class: "form written" }, about.note && h("p", null, about.note), byAssistant(about, "note") && h("small", null, "Written by an assistant."), tags.length > 0 && h("div", { class: "row" }, tags));
}

export const noteButton = (app, run) => button("Note…", () => writeNote(app, run), "text", { "data-does": "note" });

function writeNote(app, run) {
  let { about } = run;
  const name = input(about.name, { maxlength: 80, placeholder: run.trained_as }), note = h("textarea", { rows: 4, maxlength: 2000 }, about.note), tags = input(about.tags.join(", ")), favourite = checkbox(about.favourite), hidden = checkbox(about.hidden);
  const used = [...new Set([...app.view.runs, ...app.view.patterns].flatMap((r) => r.about.tags))].slice(0, 12);
  const { close } = dialog(`Note on run ${run.id}`, form("Save", async () => {
    try {
      await app.act("note_run", { run: run.id, seen: about.revision, name: name.value, note: note.value, tags: tags.value.split(","), favourite: favourite.checked, hidden: hidden.checked });
    } catch (error) {
      if (error.code !== "stale") throw error;
      about = error.details[0].now;
      error.message += " Your words are still here. Save again to put them in its place.";
      throw error;
    }
    close();
    await app.reload();
    toast("Saved.");
    tell(`The note on run ${run.id} is saved.`);
  }, field("Name", name, "Shown in place of the kind of model. Empty gives that back."), field("Note", note, "What you tried and what you think of it. It goes into the model card when you register this run."),
  field("Tags", tags, `Up to 10, with commas between them.${used.length ? ` In use: ${used.join(", ")}.` : ""}`), h("div", null, tick("Favourite", favourite), tick("Hide it in the list of runs", hidden)), h("small", null, "The run itself does not change. The log says that the note changed, not what it says.")), [closer("Cancel")]);
}
