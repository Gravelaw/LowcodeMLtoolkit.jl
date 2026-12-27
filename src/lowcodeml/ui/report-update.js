// Results whose table has changed: working them out again, and the new one beside the old.
import { button, fold, h, list, plural, post, put, toast, url, when } from "./core.js";
import { drawAgain } from "./drawings.js";
import { drawn } from "./chart-file.js";

const at = (app, f, what) => `${app.home()}/findings/${url(f.id)}/${what}`;

/** Draws what an update could not draw outside the browser. Resolves with whether something was drawn. */
export async function drawUpdates(app, findings) {
  const waiting = findings.flatMap((f) => [f.next?.drawing && [f, f.next.drawing, true], f.drawing && [f, f.drawing, false]].filter(Boolean));
  for (const [f, answer, of_next] of waiting) {
    const made = (await drawAgain(app, f, answer)) ?? {};
    await put(at(app, f, "drawn"), { made, of_next }).catch(() => null); // somebody else took it meanwhile
  }
  return waiting.length > 0;
}

/** Work results out again, those of these ids or all whose table has changed. */
async function update(app, keys, title) {
  const done = await app.run("update_report", keys ? { keys } : {}, title, { at: app.address("report") });
  if (!done) return;
  const { updated, stayed } = done;
  toast([updated.length > 0 && `${plural(updated.length, "new result")} beside the old. Choose which to keep.`, stayed.length > 0 && `${plural(stayed.length, "result")} stayed as ${stayed.length === 1 ? "it is" : "they are"}: ${stayed.map((s) => s.why).join(" ")}`].filter(Boolean).join(" "), !updated.length);
  app.reload();
}
export const updateButton = (app, f, words = "Update") => button(words, () => update(app, [f.id], `Update ${f.title}`), words === "Update" ? "" : undefined, { "aria-label": `${words}: ${f.title}`, title: "Works it out again. The old result stays until you choose the new one." });

/** Above the results: how many rest on tables that have changed, and the choice for all of them at once. */
export function updatesPart(app, findings) {
  const old = findings.filter((f) => f.changed && f.can_update && !f.update), waiting = findings.filter((f) => f.update);
  const settle = (what, words) => button(words, async () => {
    for (const f of waiting) await post(at(app, f, what));
    app.reload();
  }, what === "take" ? "main" : "");
  return [
    old.length > 1 && h("div", { class: "notice warn" }, h("p", null, `${plural(old.length, "result")} rest on tables that have changed since.`), h("div", { class: "row" }, button(`Update all ${old.length}`, () => update(app, null, "Update the report")))),
    waiting.length > 1 && h("div", { class: "notice beside" }, h("p", null, `${plural(waiting.length, "result")} have a new one beside them.`), h("div", { class: "row" }, settle("take", "Take all new ones"), settle("keep", "Keep all old ones"))),
  ].filter(Boolean);
}

/** The new result beside the old one: what differs, and which one stays. */
export function besidePart(app, f) {
  const { update: u, next } = f, choose = (what, words, kind) => button(words, async () => {
    await post(at(app, f, what));
    toast(what === "take" ? "The report has the new result." : "The old result stays.");
    app.reload();
  }, kind, { "aria-label": `${words}: ${f.title}` });
  const pictures = [next, ...(next.more ?? [])].filter((part) => part.image).map((part) => drawn(part.image, part.title ?? f.title));
  return h("div", { class: "notice beside", role: "group", "aria-label": `New result for ${f.title}` },
    h("p", null, h("b", null, `Worked out again ${when(u.date)}`)), u.text && h("p", null, u.text), u.shown.length > 0 && list(u.shown), u.folded.length > 0 && fold(plural(u.folded.length, "more number"), list(u.folded)),
    u.notes.map((n) => h("p", null, h("small", null, n))), pictures.length > 0 && fold(pictures.length === 1 ? "New picture" : "New pictures", pictures),
    h("div", { class: "row" }, choose("take", "Take the new one", "main"), choose("keep", "Keep the old one", "")));
}
