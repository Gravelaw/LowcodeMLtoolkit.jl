// Disk space, on the Data page: what no table uses any more, what would be lost, and deleting it for good.
import { button, checkbox, closer, dialog, form, h, list, notice, plural, section, size, table, tick, toast } from "./core.js";

export async function spacePage(app) {
  const found = await app.act("disk_space");
  const back = h("p", null, h("a", { href: app.address("data") }, "Back to the tables"));
  const lead = h("p", { class: "lead" }, found.items.length ? `${size(found.can_be_freed)} can be freed` : "Nothing to clean up");
  const about = h("p", null, `This project takes up ${size(found.project)}. The disk has ${size(found.disk_free)} free.`);
  if (!found.items.length) return h("div", { class: "says" }, back, lead, about, h("p", null, "Every file is in use by a table. When you remove a table, or change its types or steps, the files left behind are listed here."));

  const safe = found.items.filter((i) => i.safe), kept = found.items.filter((i) => !i.safe);
  const picked = new Set(safe.map((i) => i.id)), bar = h("div", { class: "row" });
  const draw = () => {
    const chosen = found.items.filter((i) => picked.has(i.id));
    bar.replaceChildren(button("Delete for good…", () => confirm(app, chosen), "main", { disabled: !chosen.length }),
      h("span", { role: "status" }, chosen.length ? `${plural(chosen.length, "item")}, ${size(chosen.reduce((sum, i) => sum + i.bytes, 0))}` : "Nothing selected"));
  };
  const items = (rows, label) => table([
    { key: "tick", label: "", render: (i) => checkbox(picked.has(i.id), { "aria-label": `Select ${i.title}`, onchange: (e) => { e.target.checked ? picked.add(i.id) : picked.delete(i.id); draw(); } }) },
    { key: "title", label: "What", wrap: true, render: (i) => [h("b", null, i.title), h("small", null, ` ${i.about}`)] },
    { key: "loses", label: "If you delete it", wrap: true, render: (i) => i.loses ?? (i.safe ? "Nothing is lost." : "No run needs it.") },
    { key: "bytes", label: "Size", num: true, render: (i) => size(i.bytes) },
  ], rows, { label });
  draw();
  return h("div", { class: "form" }, back, lead, about,
    safe.length > 0 && section("Safe to delete", null, h("p", null, "Copies the app made from your data. They can be made again."), items(safe, "Safe to delete")),
    kept.length > 0 && section("Think before you delete", null, h("p", null, "Imported data of tables you removed or replaced, and rows that runs still use. To get them back you would have to import the file again. Your own original file is never touched."), items(kept, "Think before you delete")),
    bar);
}

function confirm(app, chosen) {
  const losses = chosen.filter((i) => i.loses), sure = checkbox(false, { required: true });
  const total = size(chosen.reduce((sum, i) => sum + i.bytes, 0));
  const { close } = dialog(`Delete ${total} for good?`, form("Delete for good", async (say) => {
    const result = await app.run("free_space", { items: chosen.map((i) => i.id), accept_losses: losses.length > 0 }, "Free up disk space", { say, at: app.address("data", { view: "space" }) });
    close();
    if (!result) return;
    toast(`Freed ${size(result.freed)}.${result.still_open.length ? ` Still open in another program, so not deleted: ${result.still_open.join(", ")}.` : ""}`, result.still_open.length > 0);
    app.reload();
  }, h("p", null, "This cannot be undone."), list(chosen.map((i) => `${i.title}, ${size(i.bytes)}`)),
  losses.length > 0 && [notice("warn", "Runs still need some of this.", list(losses.map((i) => `${i.title}: ${i.loses}`))), tick("I understand that these runs lose their rows", sure)]), [closer("Cancel")]);
}
