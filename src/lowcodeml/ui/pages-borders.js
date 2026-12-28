// The files with borders for maps: which ones the project has, adding one and deleting one. borders.py reads them.
import { button, closer, dialog, field, form, h, input, plural, toast, upload } from "./core.js";

/** Asks for a GeoJSON file. `done(borders)` gets what was added. */
export function openBorders(app, done) {
  const file = h("input", { type: "file", accept: ".geojson,.json", required: true }), name = input("", { maxlength: 80 });
  file.addEventListener("change", () => (name.value ||= file.files[0]?.name.replace(/\.(geo)?json$/i, "") ?? ""));
  const { close } = dialog("Add borders", form("Add", async (say) => {
    const chosen = file.files[0];
    if (chosen.size > 20 * 1024 * 1024) throw Object.assign(new Error("This file is larger than 20 MB. Take one with simpler outlines, often called “generalised” or “low resolution”."), { control: file });
    const sent = await upload(app.id, chosen, say);
    if (!sent) return;
    const added = await app.act("add_borders", { upload: sent.upload, name: name.value.trim() || null });
    close();
    toast(`${added.name} has ${plural(added.places, "place")}.`);
    await done(added);
  }, field("File", file, "GeoJSON, up to 20 MB. Statistics offices and mapping agencies offer such files. It stays in this project."), field("Name", name)), [closer("Cancel")]);
}

/** Deletes a file of borders. The file itself, outside the project, stays. */
export async function dropBorders(app, name, done) {
  const { close } = dialog(`Delete the borders ${name}?`, h("p", null, "Charts and dashboards that use them will say that they are gone. Tables stay as they are."), [closer("Cancel"), () => button("Delete", async () => {
    await app.act("remove_borders", { name });
    close();
    toast(`${name} is deleted.`);
    await done();
  }, "main")]);
}
