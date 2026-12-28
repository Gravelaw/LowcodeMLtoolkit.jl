// Deleting a whole project, on "Project settings": what goes, what stays, who would notice, and then the list of projects.
import { button, checkbox, closer, dialog, fold, forgetProject, form, get, h, list, notice, plural, post, size, tick, toast } from "./core.js";

export const deletePart = (app) => fold("Delete this project", h("p", null, "Its tables, charts, runs, models and report go for good. You see what goes before you confirm."),
  h("div", { class: "row" }, button("Delete this project…", () => ask(app))));

/** Many names are cut, because a repository can have hundreds of files. */
const some = (names) => (names.length > 8 ? [...names.slice(0, 8), `and ${names.length - 8} more`] : names);

async function ask(app) {
  const id = app.id, home = app.home(), found = await get(`${home}/deletion`);
  if (app.id !== id) return;
  const { exports, loses, stays } = found, keep = checkbox(false), sure = checkbox(false, { required: true });
  const holds = [[found.tables, "table"], [found.runs, "run"], [found.models, "model"]].filter(([n]) => n).map(([n, word]) => plural(n, word));
  const { box, close } = dialog(`Delete ${id}?`, form("Delete project", async () => {
    const done = await post(`${home}/deletion`, { name: id, created: found.created, keep_exports: keep.checked, accept_losses: loses.length > 0 });
    forgetProject(id);
    if (app.looked?.id === id) app.looked = null;
    close();
    if (app.id === id) location.hash = "#/";
    tell(done);
  }, h("p", null, h("b", null, "This cannot be undone. "), `It frees ${size(found.bytes)}.`),
  list([`Goes: ${holds.length ? `${holds.join(", ")}, with ` : ""}the charts, the report, the test rows set aside and the log.`,
    "Stays: your original files, and what you saved for all projects.",
    ...(stays.length ? [["Stays, because Ithax-ML did not make it: ", some(stays).join(", "), "."]] : [])]),
  h("p", null, h("small", null, `In ${found.folder}`)),
  exports.files > 0 && tick(`Keep the exports folder, with ${plural(exports.files, "file")} (${size(exports.bytes)}) that you saved`, keep),
  loses.length > 0 && [notice("warn", "This project is still in use.", list(loses)), tick("I understand what is lost", sure)]), [closer("Cancel")]);
  box.querySelector(".go > .main").classList.add("delete");
  box.querySelector(".go > button:not(.main)").focus(); // so that pressing Enter twice deletes nothing
}

function tell(done) {
  const left = done.schedules.filter((s) => !s.removed);
  if (left.length) dialog(`${done.deleted} is deleted, but not its schedule`, h("div", { class: "form" }, h("p", null, "Your computer still starts an update every day, which will fail. To take it away, paste this into a terminal:"), left.map((s) => h("pre", null, s.off))));
  const more = done.waits ? " Some files are open in another program. They go when Ithax-ML starts the next time." : done.stays.length ? ` In its folder stays: ${some(done.stays).join(", ")}.` : "";
  toast(`${done.deleted} is deleted, ${size(done.freed)} freed.${more}`, done.waits || done.stays.length > 0);
}
