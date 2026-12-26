// Read the file of a table once more: where it is, and what was new.
import { ApiError, button, h, plural, problem, size, toast } from "./core.js";
import { addData } from "./pages-add.js";

const day = (iso) => new Date(iso).toLocaleDateString([], { dateStyle: "medium" });

/** Where the rows of a table came from, with a button that looks there again. A file that was sent has no place.
 *  `details` is the button for all the rest. */
export function fromWhere(app, name, info, details) {
  const { place, source } = info, said = h("div", { role: "status", style: { flex: "1 0 100%" } });
  if (source.inputs || source.copied || source.remote) return [details];
  const byHand = (file, words) => button(words, () => addData(app, { as: name, file }), "text");
  if (!place) return [byHand(null, "Update from a newer file…"), details];
  const update = button("Update", async () => {
    update.disabled = true;
    said.replaceChildren();
    try {
      const done = await app.run("refresh", { table: name }, `Update ${name}`, { always: true });
      if (!done) return;
      if (!done.fresh) return void said.replaceChildren(h("p", null, done.said));
      const old = done.now_outdated, differs = done.compared?.says.length ?? 0;
      toast([done.said, differs > 0 && `${plural(differs, "difference")}, listed under File.`, old.length > 0 && `Now out of date: ${old.join(", ")}.`].filter(Boolean).join(" "));
      app.reload();
    } catch (error) {
      // What only a person can answer is asked where a file is looked at before it is added.
      const other = error instanceof ApiError && !["not_reached", "being_written", "locked", "forbidden", "offline"].includes(error.code);
      said.replaceChildren(problem(error), ...(other ? [h("p", null, `${name} stays as it is. `, byHand(place.file ?? null, "Look at the file…"))] : []));
    } finally {
      update.disabled = false;
    }
  }, "", { "aria-label": `Update ${name} from its ${place.kind === "folder" ? "folder" : "file"}` });
  return [h("p", null, "From ", h("code", null, place.path), place.more > 0 && ` and ${plural(place.more, "more part")}`, `, read ${day(info.imported)} `, h("small", null, `${plural(info.original.rows, "row")}, ${size(source.bytes)}`)), update, byHand(null, "Take another file…"), details, said];
}
