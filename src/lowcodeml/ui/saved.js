// What somebody keeps for all projects: fixes with new columns, preparations, values to try, blocks of networks and
// reports as patterns.
// One dialog for every kind. It lists them, saves another one, and carries them to another computer as a file.
import { button, checks, closer, dialog, field, fold, form, h, input, list, more, notice, plural, problem, save, select, table, tell, toast } from "./core.js";

const KINDS = {
  fixes: { title: "Saved fixes and new columns", none: "No fixes are saved yet.", use: "Use…", all: "Save fixes for all projects", start: "Save the fixes of this table…", gone: "Tables that use them keep their own copy." },
  preparation: { title: "Saved preparations", none: "No preparation is saved yet.", use: "Use", all: "Save this preparation for all projects", start: "Save these settings…", gone: "Tables and runs that use it keep their own copy." },
  search: { title: "Saved values to try", none: "No values to try are saved yet.", use: "Use", all: "Save these values for all projects", start: "Save these values…", gone: "Runs that used them keep their own copy." },
  report: { title: "Saved report patterns", none: "No report is saved as a pattern yet.", use: "Use…", all: "Save this report for all projects", start: "Save this report as a pattern…", gone: "Reports that were made from it stay." },
  summary: { title: "Saved summaries", none: "No summary is saved yet.", use: "Use", all: "Save this summary for all projects", start: "Save this summary…", gone: "Tables that use it keep their own copy." },
  block: { title: "Your saved blocks", none: "No block is saved yet. Choose several blocks on a drawing and press Make one block.", gone: "Networks that use it keep their own copy." },
};
const HOLDS = { number: "a number", text: "text", "yes/no": "yes or no", date: "a date", time: "a date with time", any: "any column" };
/** What stands before the names of columns, or for a report of tables, that a saved thing is about. */
const about = { fixes: "Needs", summary: "Reads", report: "Asks about" };
const day = (iso) => new Date(iso).toLocaleDateString([], { dateStyle: "medium" });
export const stampOf = ({ name, version, checksum }) => ({ name, version, checksum });
/** Such as "customers, version 3". */
export const stampWords = (stamp) => `${stamp.name}, version ${stamp.version}${stamp.changed ? ", with changes" : ""}`;
/** Values that somebody typed in and that would go along to other projects. */
const valuesNote = (values) => values.length > 0 && notice("warn", "These values go along. Look whether they may be seen in other projects.", list(values.map((v) => `${v.where}: ${v.values.join(", ")}`)));

/**
 * The dialog behind "Saved…".
 * `keep`: what can be saved here, `{ steps, given }`. `given(ticked)` is asked of the engine; `steps` are fixes to tick, in words.
 * `use(one)`: take a saved one. It gets everything that is in it, and may refuse by throwing. Without it, they are only listed.
 * `renew`: the name and version to take in place of an earlier one, for fixes that are in the table already.
 * `fits(one)`: a sentence that says why one cannot be used here, or nothing.
 */
export function savedDialog(app, kind, { name, keep, use, renew, fits = () => null, changed = () => {} }) {
  const words = KINDS[kind], place = h("div", { class: "form" });
  const view = (title, ...parts) => {
    const head = h("h3", { tabindex: -1 }, title);
    place.replaceChildren(h("p", null, button("← All saved", () => show(), "text")), head, ...parts.filter(Boolean));
    head.focus({ preventScroll: true });
    box.scrollTop = 0;
  };
  const file = h("input", { type: "file", accept: ".json", hidden: true, "aria-label": "Choose a file", onchange: async () => {
    const [chosen] = file.files;
    file.value = "";
    if (chosen) await fromFile(chosen).catch((error) => said.replaceChildren(problem(error)));
  } }), said = h("div", { role: "alert" });

  async function show(message = "") {
    const { saved } = await app.act("saved", { kind, table: name });
    place.replaceChildren(...[
      saved.length ? h("ul", { class: "saved-list" }, saved.map(line)) : h("p", null, words.none),
      h("div", { class: "row" }, keep && button(words.start, saveView), button("Add from a file…", () => file.click()), file), said,
      h("small", null, "They are kept on this computer for all your projects. A project gets its own copy, so deleting or changing one here changes no project."),
    ].filter(Boolean));
    said.replaceChildren();
    if (message) tell(message);
  }
  function line(one) {
    const why = one.damaged ? one.why : fits(one), lacks = one.missing ?? [], made = [`Version ${one.version}`, one.created && day(one.created)].filter(Boolean).join(", ");
    const needs = Object.keys(one.needs ?? {});
    return h("li", null, h("div", null, h("b", null, one.name), h("small", null, made), one.note && h("span", null, one.note),
      needs.length > 0 && h("small", null, `${about[kind] ?? "Has settings for"} ${needs.join(", ")}.${lacks.length ? ` Not in ${name}: ${lacks.join(", ")}.` : ""}`),
      why && h("small", { class: one.damaged ? "bad" : null }, why),
      !one.damaged && kind !== "block" && fold("What is in it", list(one.words))),
    h("div", { class: "row" }, use && !why && button(words.use, () => take(one), "", { "aria-label": `Use ${one.name}` }),
      more(!one.damaged && button("Save as a file", async () => {
        const made = await app.act("saved_file", { kind, name: `${one.name}@${one.version}` });
        save(new Blob([made.text], { type: "application/json" }), made.name);
      }, "text"), button("Delete…", () => forget(one), "text"))));
  }
  async function take(one) {
    try {
      if (kind === "fixes") return await matchView(one);
      await use(await app.act("saved_one", { kind, name: `${one.name}@${one.version}`, table: name }));
      close();
    } catch (error) {
      said.replaceChildren(problem(error));
    }
  }
  const forget = (one) => dialog(`Delete ${one.name}?`, h("p", null, `${one.versions.length > 1 ? `All ${one.versions.length} versions go.` : ""} ${words.gone}`.trim()), [(shut) => button("Delete", async () => {
    await app.act("delete_saved", { kind, name: one.name });
    shut();
    changed();
    await show(`${one.name} is deleted.`);
  }, "delete"), closer("Cancel")]);

  /** Save something of this project: what goes along, under which name. */
  async function saveView() {
    const called = input("", { maxlength: 60, required: true }), note = input("", { maxlength: 300 }), seen = h("div", { class: "form" }), written = h("div"), again = h("small", { role: "status" });
    const ticks = keep.steps && checks("Fixes to save", keep.steps.map((s, i) => [String(i + 1), s]), keep.steps.map((_, i) => String(i + 1)));
    let texts = null; // the titles and texts of a report, to tick
    const given = () => ({ ...keep.given(ticks?.chosen.map(Number)), ...(texts && { texts: texts.chosen }) });
    let known = {}, turn = 0;
    const named = () => {
      const old = Object.keys(known).find((n) => n.toLowerCase() === called.value.trim().toLowerCase());
      again.textContent = old ? `${old} is there already. This becomes its next version, and the earlier ones stay.` : "";
    };
    const look = async () => {
      const mine = ++turn;
      if (ticks && !ticks.chosen.length) return seen.replaceChildren(h("p", null, "Tick at least one fix."));
      try {
        const found = await app.act("look_to_save", { kind, ...given() });
        if (mine !== turn) return;
        known = Object.fromEntries(found.names.map((n) => [n, true]));
        named();
        const needs = Object.entries(found.needs);
        if (found.written && !texts) {
          texts = checks("Titles and texts to save", found.written.map((w) => [w.key, `${w.where}: ${w.text}`]), found.written.filter((w) => w.goes).map((w) => w.key), "Other projects get what you tick. Those without a tick hold a number or a label of a table, which may name somebody. A result without its title is called “Result”.");
          texts.addEventListener("change", look);
          written.replaceChildren(texts);
        }
        seen.replaceChildren(...[!ticks && kind !== "report" && fold("What is saved", list(found.words)), needs.length > 0 && h("p", null, `${about[kind] ?? "Has settings for"} ${needs.map(([c, k]) => (k === "any" ? c : `${c} (${k})`)).join(", ")}.`), found.left_out && notice("beside", "These results stay behind, because they belong to a run or a picture of this project.", list(found.left_out)), valuesNote(found.values), h("small", null, kind === "report" ? "No number of a result is saved. Numbers that you typed into a text become “…”." : "No rows are saved, and nothing that was learned from them.")].filter(Boolean));
      } catch (error) {
        if (mine === turn) seen.replaceChildren(problem(error));
      }
    };
    ticks?.addEventListener("change", look);
    ticks?.addEventListener("click", (e) => e.target.closest("button") && look());
    called.addEventListener("input", named);
    view(words.all, form("Save", async () => {
      const made = await app.act("save_for_all", { kind, name: called.value.trim(), note: note.value.trim(), ...given() });
      changed(made);
      await show();
      toast(made.unchanged ? `${made.name} is the same as before, so it stays version ${made.version}.` : `Saved as ${made.name}, version ${made.version}, for all projects.`);
    }, field("Name", called), again, ticks, field("Note", note, "What it is good for."), written, seen));
    called.focus();
    await look();
  }

  async function fromFile(chosen) {
    if (chosen.size > 2 * 2 ** 20) throw new Error("Files above 2 MB are not read as saved things.");
    const text = await chosen.text(), found = await app.act("read_saved_file", { text, only: kind }), called = input(found.name, { maxlength: 60, required: true });
    view(`Add ${found.name}`, form("Add", async () => {
      const made = await app.act("read_saved_file", { text, only: kind, name: called.value.trim(), keep: true });
      changed(made);
      await show();
      toast(`${made.name}, version ${made.version}, is added.`);
    }, field("Name", called, found.taken ? "There is one with this name. This becomes its next version. Give another name to keep them apart." : null),
    found.note && h("p", null, found.note), kind !== "block" && list(found.words), valuesNote(found.values)));
  }

  /** Which columns of this table the fixes use, and what the first rows become. */
  async function matchView(one, instead = false) {
    const ref = `${one.name}@${one.version}`, found = await app.act("match_fixes", { table: name, ref, instead }), needed = Object.entries(found.columns);
    const shown = h("div", { class: "form", "aria-live": "polite" }), names = {};
    const boxes = Object.fromEntries(needed.map(([c, f]) => [c, select([["", "Choose a column"], ...f.choices], f.found ?? "", () => look())]));
    const fresh = Object.fromEntries(found.taken.map((c) => [c, input(`${c} 2`, { maxlength: 60, onchange: () => look() })]));
    const same = needed.filter(([, f]) => f.same), other = needed.filter(([, f]) => !f.same), without = other.filter(([, f]) => !f.choices.length);
    const read = () => {
      for (const [c, box] of Object.entries({ ...boxes, ...fresh })) names[c] = box.value.trim();
      return names;
    };
    let turn = 0;
    const look = async () => {
      const mine = ++turn, open = Object.entries(read()).filter(([, n]) => !n).map(([c]) => c);
      if (open.length) return shown.replaceChildren(h("p", null, `Choose a column for ${open.join(", ")} to see what the rows become.`));
      try {
        const tried = await app.act("use_fixes", { table: name, ref, names: { ...names }, instead, save: false });
        if (mine !== turn) return;
        shown.replaceChildren(...[h("h4", null, `${plural(tried.rows.length, "row")} after these fixes`), table(Object.keys(tried.rows[0] ?? {}).map((c) => ({ key: c, label: c })), tried.rows, { label: "Rows after these fixes" }),
          tried.removed > 0 && h("small", null, `They leave out ${tried.removed.toLocaleString("en-US")} of the first ${plural(tried.looked_at, "row")}.`), fold("The fixes", list(tried.words))].filter(Boolean));
      } catch (error) {
        if (mine === turn) shown.replaceChildren(problem(error));
      }
    };
    const pick = ([c, f]) => field(c, boxes[c], `${f.found ? `There is no ${c} in ${name}. Is it this one?` : `There is no ${c} in ${name}.`} It holds ${HOLDS[f.kind]}.`);
    const split = app.view.split, warned = split?.table === name && !split.stale;
    view(instead ? `Take version ${one.version} of ${one.name}` : `Use ${one.name} in ${name}`,
      instead && h("p", null, "It takes the place of the fixes that came from the earlier version. Your other fixes stay."),
      without.length ? notice("warn", `${name} has no column that could be ${without.map(([c, f]) => `${c} (${HOLDS[f.kind]})`).join(", ")}. Change the type of a column first, or choose other fixes.`)
        : form(instead ? "Take this version" : `Add to ${name}`, async () => {
          const done = await app.act("use_fixes", { table: name, ref, names: { ...read() }, instead, revision: app.view.revision });
          close();
          await use(done, `Saved. ${done.added === 1 ? "1 fix" : `${done.added} fixes`} from ${one.name}, version ${one.version}, ${done.added === 1 ? "is" : "are"} in ${name}.`);
        }, other.map(pick), found.taken.map((c) => field(`New name for ${c}`, fresh[c], `${name} already has a column ${c}.`)),
        same.length > 0 && (other.length ? fold(`${plural(same.length, "column")} with the same name`, same.map(([c]) => field(c, boxes[c]))) : fold("Columns they use", same.map(([c]) => field(c, boxes[c])))), warned && notice("warn", "Test rows are already set aside. After new fixes you have to set them aside again."), shown));
    if (!without.length) await look();
  }

  const { box, close } = dialog(words.title, place, [closer()]);
  box.classList.add("large");
  (renew ? matchView(renew, true) : show()).catch((error) => place.replaceChildren(problem(error)));
}

/** A line that says that a newer version is there, with a button that looks at it. */
export const newerNote = (what, version, look) => h("p", null, h("small", null, `${what} has a newer version, ${version}. Nothing changes unless you take it. `), button("Look at it…", look, "text", { "aria-label": `Look at version ${version} of ${what}` }));
