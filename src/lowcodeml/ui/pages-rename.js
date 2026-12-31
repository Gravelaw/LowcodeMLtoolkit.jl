// Another name for a whole project: its folder gets it, too, and what was typed on the pages goes along.
import { blame, closer, dialog, field, form, get, h, input, list, moveProject, notice, put, toast } from "./core.js";
import { stopFirst } from "./pages-delete.js";

export async function renameProject(app) {
  const id = app.id, home = app.home(), found = await get(`${home}/name`);
  if (app.id !== id) return;
  if (found.in_the_way.length) return stopFirst(app, found.in_the_way, renameProject);
  const name = input(id, { required: true, maxlength: 64 }), { loses } = found;
  const { close } = dialog(`Rename ${id}`, form("Rename", async () => {
    const done = await blame(name, put(`${home}/name`, { name: name.value, created: found.created, accept_losses: loses.length > 0 }));
    moveProject(id, done.name);
    if (app.looked?.id === id) app.looked.id = done.name;
    close();
    if (app.id === id) location.hash = location.hash.replace(/^#\/[^/?]+/, () => `#/${encodeURIComponent(done.name)}`);
    tell(done);
  }, field("Name", name, "The folder gets this name, too. Everything in the project stays."),
  loses.length > 0 && notice("warn", "Something outside this project uses its name.", list(loses))), [closer("Cancel")]);
  name.select();
}

function tell(done) {
  const { schedules } = done;
  if (schedules.length) dialog(`Make the daily updates of ${done.name} again`, h("div", { class: "form" }, h("p", null, "Your computer no longer runs them. Paste this into a terminal:"),
    schedules.map((s) => h("pre", null, s.removed ? s.again : `${s.off}\n${s.again}`))));
  toast(`${done.before} is now ${done.name}.`);
}
