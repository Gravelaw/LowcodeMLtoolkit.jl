// Deploy, "Corrected by hand": a kept forecast, somebody's own numbers beside it, and later which of the two was closer.
import { chart, legendOf, timeline } from "./charts.js";
import { ApiError, blob, button, closer, dialog, field, fold, form, h, input, list, notice, num, pct, plural, save, section, select, table, toast, url, when } from "./core.js";
import { axis, picker, T } from "./pages-forecast.js";
import { person, remember } from "./pages-model.js";

const day = (text) => text.replace(/ 00:00:00.*$/, "");
const span = (f) => (f.from === f.to ? day(f.from) : `${day(f.from)} to ${day(f.to)}`);
const percent = (r, v) => (v == null ? "" : r.metric === "wape" ? pct(v, 1) : num(v));

/** The kept forecasts of a model, and the one that is open. `source` is {run} or {model}. */
export function correctionsSection(app, source) {
  const holder = h("div", { class: "form" });
  let latest = 0;
  const all = async (note = null) => {
    const mine = ++latest, found = await app.act("kept_forecasts", source).catch((error) => ({ error }));
    if (mine !== latest) return;
    if (found.error) return holder.replaceChildren(notice("bad", found.error.message));
    holder.replaceChildren(...[note, !found.forecasts.length && h("p", null, "Nothing kept yet. Make a forecast at the left, then choose \"Correct by hand\" below it. The forecast stays as it is, your numbers stand beside it, and once you know what happened, you see which were closer."),
      found.together?.words && h("p", { class: "lead" }, `All together: ${found.together.words}`),
      found.forecasts.length > 0 && table([
        { key: "forecast", label: "Forecast", render: (f) => button(`${f.forecast}, ${span(f)}`, () => open(f.forecast), "text") }, { key: "created", label: "Made", render: (f) => when(f.created) },
        { key: "corrections", label: "Corrections", num: true, render: (f) => num(f.result.corrections) }, { key: "before", label: "Error of the forecast", num: true, render: (f) => percent(f.result, f.result.before) }, { key: "after", label: "With your numbers", num: true, render: (f) => percent(f.result, f.result.after) },
      ], found.forecasts, { label: "Kept forecasts" })].filter(Boolean));
  };
  const show = (r) => {
    latest += 1;
    holder.replaceChildren(...kept(app, r, { show, all }).flat(9).filter(Boolean));
  };
  const open = async (forecast, series = null) => show(await app.act("kept_forecast", { forecast, series }));
  all();
  const node = section("Corrected by hand", null, holder);
  return { node, keep: async (table_) => {
    show(await app.act("keep_forecast", { ...source, source: table_ }));
    toast("The forecast is kept.");
    node.scrollIntoView({ block: "start" });
  } };
}

function kept(app, r, { show, all }) {
  const see = async (series) => show(await app.act("kept_forecast", { forecast: r.forecast, series })), { result } = r, ranged = r.rows.some((p) => p.low != null);
  const known = r.rows.some((p) => p.happened != null), mine = r.rows.some((p) => p.yours != null), many = Object.keys(r.corrected).length;
  const title = `Forecast ${r.forecast} of ${r.target}${r.names.length ? `, ${r.series}` : ""}, corrected by hand`, [times, at] = axis(r.rows), points = (key) => r.rows.map((p) => [at(p), p[key]]);
  const lines = [mine && { name: "yours", tone: "--c2", points: points("yours") }, { name: "forecast", tone: "--c1", points: points("forecast") }, known && { name: "happened", tone: "--ink", points: points("happened") }].filter(Boolean);
  const columns = [{ key: "time", label: "Period" }, T("forecast", "Forecast"), ...(ranged ? [T("low", "Low"), T("high", "High")] : []), T("yours", "Yours"), { key: "reason", label: "Reason" }, { key: "by", label: "Person" }, ...(known ? [T("happened", "What happened")] : [])];
  const text = result.words ?? `${plural(result.corrections, "correction")} by hand.`;
  return [h("div", { class: "row" }, button("All kept forecasts", () => all(), "text")),
    h("p", null, `Made on ${when(r.created)} from ${r.source}, for ${span(r)}. It never changes, and models do not learn from your numbers.`),
    result.words && h("p", { class: "lead" }, result.words),
    r.compared?.locked > 0 && notice("warn", `${plural(r.compared.locked, "period")} of the test rows are left out until the final evaluation.`),
    r.compared?.notes.length > 0 && notice("warn", "Read before you use it:", list(r.compared.notes)),
    picker(r, see), many > 1 && h("small", null, `Corrected: ${Object.keys(r.corrected).slice(0, 8).join(", ")}${many > 8 ? ` and ${many - 8} others` : ""}.`),
    chart({ title, svg: timeline(title, { times, lines, bands: ranged ? [{ points: r.rows.map((p) => [at(p), p.low, p.high]) }] : [] }, { y: r.target }), legend: legendOf([[ranged ? `Forecast, with the range for ${pct(r.level, 0)} of the values` : "Forecast", "--c1"], mine && ["Yours", "--c2"], known && ["What happened", "--ink"]].filter(Boolean)), data: { columns, rows: r.rows }, keep: (picked) => app.keep({ from: r, title, table: r.source, text, notes: r.notes, method: `Forecast by ${r.model ?? `run ${r.run}`}, with corrections by hand`, ...picked }) }),
    numbersForm(app, r, see), byFile(app, r, see), compareForm(app, r, show),
    ["person", "reason"].map((what) => r[`by_${what}`].length > 0 && fold(`Per ${what}`, table([{ key: what === "person" ? "by" : what, label: what === "person" ? "Person" : "Reason", wrap: true }, { key: "corrections", label: "Corrections", num: true, render: (g) => num(g.corrections) }, { key: "before", label: "Error of the forecast", num: true, render: (g) => percent(g, g.before) }, { key: "after", label: "With your numbers", num: true, render: (g) => percent(g, g.after) }], r[`by_${what}`], { label: `Corrections per ${what}` }))),
    h("div", { class: "row" }, button("Delete…", () => dialog(`Delete forecast ${r.forecast}?`, h("p", null, `Its ${plural(result.corrections, "correction")} and the comparison go with it. They cannot be brought back.`), [() => button("Delete", async () => {
      await app.act("delete_forecast", { forecast: r.forecast });
      document.querySelector("dialog[open]")?.close();
      all();
    }, "delete"), closer("Keep it")]), "text"))];
}

function numbersForm(app, r, see) {
  const by = person(), common = input("", { placeholder: "A trade fair", maxlength: 200 });
  const boxes = r.rows.map((p) => ({ p, value: input(p.yours ?? "", { type: "number", step: "any", "aria-label": `Your number for ${p.time}` }), why: input(p.reason ?? "", { maxlength: 200, "aria-label": `Reason for ${p.time}` }) }));
  const rows = boxes.map((b) => ({ ...b.p, ...b, range: b.p.low == null ? "" : `${num(b.p.low)} to ${num(b.p.high)}` }));
  return form("Save corrections", async () => {
    const changes = boxes.flatMap(({ p, value, why }) => {
      const typed = value.value.trim() === "" ? null : Number(value.value), reason = why.value.trim() || (typed !== p.yours ? common.value.trim() : p.reason ?? "");
      if (typed === (p.yours ?? null) && (typed === null || reason === (p.reason ?? ""))) return [];
      if (typed !== null && !reason) throw Object.assign(new ApiError({ title: `Give a reason for ${p.time}, so that later you can see which ones were good.` }), { control: why });
      return [{ time: p.time, value: typed, reason, ...(r.names.length ? { series: r.series } : {}) }];
    });
    if (!changes.length) throw new ApiError({ title: "Type a number beside at least one period first." });
    await app.act("correct_forecast", { forecast: r.forecast, changes, by: by.value });
    remember(by);
    toast(`${plural(changes.length, "change")} saved.`);
    await see(r.series);
  }, h("h3", null, "Your numbers"), h("small", null, "Leave a period empty to go with the forecast."),
  table([{ key: "time", label: "Period", head: true }, T("forecast", "Forecast"), rows[0].range && { key: "range", label: "Range" }, { key: "value", label: "Your number", render: (x) => x.value }, { key: "why", label: "Reason", render: (x) => x.why }, r.rows.some((p) => p.by) && { key: "by", label: "Person", render: (x) => x.by ?? "" }], rows, { label: "Your numbers" }),
  h("div", { class: "two" }, field("Reason for those without one", common), field("Your name", by)));
}

function byFile(app, r, see) {
  const names = Object.keys(app.view.tables), from = select([["", "Choose a table"], ...names.map((n) => [n, n])], ""), by = person(), reason = input("", { maxlength: 200 });
  const taken = form("Take over its numbers", async () => {
    if (!from.value) throw Object.assign(new ApiError({ title: "Choose the table with your numbers first." }), { control: from });
    const made = await app.act("read_corrections", { forecast: r.forecast, source: from.value, by: by.value, reason: reason.value });
    remember(by);
    toast(`${plural(made.changed, "correction")} saved.`);
    await see(r.series);
  }, field("The filled-in file", from, ["Add it on the ", h("a", { href: app.address("data") }, "Data page"), " first."]), h("div", { class: "two" }, field("Reason for rows without one", reason), field("Your name", by)));
  return fold("Correct it in Excel", h("p", null, "Download the forecast, fill in the columns your_number and reason, and bring the file back. Empty rows change nothing."), button("Download as CSV", async () => {
    const name = (await app.act("write_forecast", { forecast: r.forecast })).path.split(/[\\/]/).at(-1);
    save(await blob(`${app.home()}/exports/${url(name)}`), name);
  }), taken);
}

function compareForm(app, r, show) {
  const names = Object.keys(app.view.tables), from = select(names, names.includes(r.compared?.source) ? r.compared.source : names.includes(r.source) ? r.source : names.at(-1));
  const about = r.compared ? `Compared with ${r.compared.source} on ${when(r.compared.at)}. ${plural(r.compared.values, "value")} known.` : "Once the periods are over, choose the table that holds them.";
  return fold("Compare with what happened", form("Compare", async () => show(await app.act("compare_forecast", { forecast: r.forecast, source: from.value })), h("p", null, about), field("Table with the new periods", from, "It has the same columns as the history.")));
}
