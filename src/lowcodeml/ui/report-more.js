// What the menu "More" of the report holds: saved versions, several reports, and how the results were made.
import { blob, button, checkbox, closer, copyText, dialog, field, fold, form, get, h, input, list, more, notice, plural, post, put, del, save, section, select, table, tick, toast, url, when } from "./core.js";
import { drawn, pixels } from "./chart-file.js";
import { savedDialog, stampWords } from "./saved.js";

const file = (title) => title.replace(/[^\w -]+/g, "").trim() || "report";

/** The buttons at the top of the report. */
export function reportActions(app, reports, title) {
  const open = reports.find((r) => r.open);
  return [
    reports.length > 1 && h("label", { class: "beside" }, h("span", null, "Report"), select(reports.map((r) => [r.id, r.title]), open.id, async (name) => {
      await put(`${app.home()}/reports/open`, { name });
      await other(app, `Now open: ${reports.find((r) => r.id === name).title}.`);
    })),
    ...more(
      button("Saved files…", () => savedFiles(app)),
      button("Copy this report…", () => copyReport(app, title, true)),
      button("New empty report…", () => copyReport(app, title, false)),
      button("Patterns for all projects…", () => patterns(app)),
      button("Folder to repeat it", () => packIt(app)),
      open.id !== "first" && button("Delete this report…", () => deleteReport(app, open)),
    ),
  ].filter(Boolean);
}

/** Another report is open. The message takes the place of an older one, whose "Undo" would act on this report. */
async function other(app, words) {
  await app.menu();
  toast(words);
  app.reload();
}

async function savedFiles(app) {
  const { editions, warnings } = await get(`${app.home()}/editions`);
  const get_it = (e) => button("Download", async () => save(await blob(`${app.home()}/editions/${e.number}`), `${file(e.title)} ${e.number}.html`), "text", { "aria-label": `Download file ${e.number}` });
  const left = (e) => (Object.values(e.holds.results ?? {}).some((one) => Object.values(one).includes("keep")) ? "Some single rows or small groups are shown" : `No single rows, no group under ${e.holds.smallest}`);
  dialog("Saved files", editions.length ? [
    h("p", null, "Every file of this project's reports that you saved, as it was. They never change, also when the tables do."), warnings.map((w) => notice("warn", w)),
    table([{ key: "number", label: "#", num: true }, { key: "title", label: "File", wrap: true, render: (e) => [h("b", null, e.title), h("br"), h("small", null, `${when(e.saved)}. ${plural(e.results, "result")}${e.files.length ? ` from ${[...new Set(e.files.map((f) => f.file))].join(", ")}` : ""}. ${left(e)}.`)] }, { key: "get", label: "", render: get_it }], editions, { label: "Saved files" }),
  ] : h("p", null, "None yet. “Save as HTML” keeps a copy here of each file that it writes."));
}

function copyReport(app, title, results) {
  const name = input(results ? `${title} (copy)` : "", { maxlength: 120, required: true });
  const { close } = dialog(results ? "Copy this report" : "New empty report", form(results ? "Copy" : "Make it", async () => {
    await post(`${app.home()}/reports`, { title: name.value, results });
    close();
    await other(app, `Now open: ${name.value}.`);
  }, field("Title", name), h("small", null, results ? "Results are shared: an update shows in both reports. Texts and the order are its own." : "What you add from now on goes into the new report. The others stay.")), [closer("Cancel")]);
}

/** The report without its numbers, kept for other projects, and those that were kept. */
function patterns(app) {
  savedDialog(app, "report", { keep: { given: () => ({}) }, use: (one) => usePattern(app, one) });
}

/** Which table here takes the place of which, and then every question again. */
function usePattern(app, one) {
  const here = Object.keys(app.view.tables), asked = Object.keys(one.needs), ref = `${one.name}@${one.version}`;
  if (asked.length && !here.length) throw new Error("This project has no table yet. Add one first.");
  const chosen = asked.map((name) => [name, select([["", "Choose a table"], ...here.map((t) => [t, t])], here.includes(name) ? name : here.length === 1 ? here[0] : "", null, { required: true })]);
  const { close } = dialog(`New report from ${one.name}`, form("Make the report", async (say) => {
    const made = await app.run("report_from_saved", { name: ref, tables: Object.fromEntries(chosen.map(([name, box]) => [name, box.value])) }, `New report from ${one.name}`, { say, always: true, at: app.address("report") });
    if (!made) return;
    close();
    await other(app, `Now open: ${made.title}, with ${plural(made.kept, "result")}.`);
    if (made.left_out.length) dialog(`${plural(made.left_out.length, "result")} left out`, [h("p", null, `These questions of ${stampWords(made.from)} do not fit the tables here:`), list(made.left_out.map((l) => `${l.title}. ${l.why}`))]);
  }, h("p", null, `It gets the headings and texts of ${stampWords(one)}. Every question is asked again of the tables here, so all numbers are those of this project. Your other reports stay as they are.`),
  chosen.map(([name, box]) => field(`Table in place of ${name}`, box))), [closer("Cancel")]);
}

function deleteReport(app, open) {
  const { close } = dialog(`Delete “${open.title}”?`, form("Delete it", async () => {
    await del(`${app.home()}/reports/${url(open.id)}`);
    close();
    await other(app, `Deleted: ${open.title}.`);
  }, h("p", null, "Results that no other report has go with it. Files that you saved stay.")), [closer("Cancel")]);
}

async function packIt(app) {
  const done = await app.run("pack_report", {}, "Folder to repeat the report", { always: true });
  if (!done) return;
  dialog("Folder to repeat it", [
    h("p", null, `It holds the report, the code of ${plural(done.results, "result")}, the versions of all packages and the checksums of your files. The data is not in it.`),
    h("p", null, h("code", null, done.folder)), done.without_numbers.length > 0 && fold(`${plural(done.without_numbers.length, "result")} without a number to compare`, list(done.without_numbers)),
    h("p", null, "Somebody with the same files runs this, and gets every number again:"), h("pre", null, done.command), button("Copy the command", () => copyText(done.command), "text"),
  ]);
}

/** "How this was done": sentences from what the project has recorded, as the file will hold them. */
export function howPart(app, found) {
  const left = new Set(found.chosen.leave_out), shown = found.parts.filter((p) => !left.has(p.key) || p.key === "tests");
  return section("How this was done", button("Change", () => changeHow(app, found), "text", { "aria-label": "Change how this was done" }),
    found.cautions.map((c) => h("p", { class: "warn" }, c)),
    shown.map((p) => h("div", { class: "form" }, h("h3", null, p.title), p.lines.length > 0 && h("p", null, (left.has(p.key) ? p.lines.slice(0, 1) : p.lines).map((l) => l.text).join(" ")), !left.has(p.key) && p.gaps.map((g) => h("p", { class: "soft" }, `${g.ask}: please add.`)))),
    h("p", null, h("small", null, "Each sentence comes from a record of this project. It stands at the end of the file.")));
}

function changeHow(app, found) {
  const { chosen, parts } = found, length = select([["short", "Short"], ["paper", "For a paper"]], chosen.length), keeps = new Map(parts.map((p) => [p.key, checkbox(!chosen.leave_out.includes(p.key))]));
  const asked = new Map([...parts.flatMap((p) => p.gaps.map((g) => [g.key, g.ask])), ...Object.keys(chosen.answers).map((key) => [key, found.asks?.[key] ?? key])]);
  const answers = new Map([...asked].map(([key]) => [key, input(chosen.answers[key] ?? "")]));
  const { close } = dialog("How this was done", form("Save", async () => {
    await put(`${app.home()}/report/methods`, { length: length.value, leave_out: [...chosen.leave_out.filter((key) => !keeps.has(key)), ...[...keeps].filter(([, box]) => !box.checked).map(([key]) => key)], answers: Object.fromEntries([...answers].map(([key, box]) => [key, box.value.trim()])) });
    close();
    app.reload();
  }, field("Length", length, "For a paper names all that journals ask for about a test."), h("fieldset", null, h("legend", null, "Parts"), h("small", null, "Cautions and the number of tests always stay."), parts.map((p) => tick(p.title, keeps.get(p.key)))),
  answers.size > 0 && h("fieldset", null, h("legend", null, "What the program cannot know"), h("div", { class: "form" }, [...asked].map(([key, ask]) => field(ask, answers.get(key)))))), [closer("Cancel")]);
}

/** One result with its picture and tables, for Word and other documents. */
export async function copyForWord(app, f) {
  const { html, text, pictures } = await get(`${app.home()}/findings/${url(f.id)}/word`);
  const make = async () => {
    const page = new DOMParser().parseFromString(html, "text/html");
    for (const place of page.querySelectorAll("[data-picture]")) {
      const { svg, alt } = pictures[place.dataset.picture], shape = drawn(svg, alt), [, , wide, high] = shape.getAttribute("viewBox").split(" ").map(Number);
      shape.setAttribute("width", wide);
      shape.setAttribute("height", high);
      const image = page.createElement("img");
      Object.assign(image, { src: await asPng(new XMLSerializer().serializeToString(shape)), alt, width: Math.round(wide), height: Math.round(high) });
      place.removeAttribute("data-picture");
      place.append(image);
    }
    return new Blob([page.body.innerHTML], { type: "text/html" });
  };
  try {
    await navigator.clipboard.write([new ClipboardItem({ "text/plain": new Blob([text], { type: "text/plain" }), "text/html": make() })]);
    toast(`Copied: the sentence${pictures.length ? ", the picture" : ""} and the numbers. Paste it into your document.`);
  } catch {
    toast("The browser refused to copy.", true);
  }
}
async function asPng(markup) {
  const image = await pixels(markup);
  return new Promise((done) => {
    const reader = new FileReader();
    reader.onload = () => done(reader.result);
    reader.readAsDataURL(image);
  });
}
