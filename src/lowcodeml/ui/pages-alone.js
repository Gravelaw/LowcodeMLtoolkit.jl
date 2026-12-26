// Combine tables: the rows that find no match, as a table of their own, and partners under nearly the same name.
import { button, checkbox, closer, dialog, empty, field, fold, form, h, input, notice, num, plural, problem, select, table, tick, toast } from "./core.js";

const SHOWN = 10; // rows to look at before they are kept
const BY_HAND = 50; // names that are shown to be paired by hand, those with the most rows first

/** Look at the rows without a match, and keep them as a table. `asked`: the combination, its added table and the side. */
export function openAlone(app, asked, from) {
  const body = h("div", { class: "form" }), node = dialog(`Rows of ${from} without a match`, body, [closer()]);
  body.closest("dialog").classList.add("large");
  const say = (text) => body.replaceChildren(...(text ? [h("p", { class: "stage", role: "status" }, `${text}…`)] : []));
  const draw = (found) => {
    if (!found.rows) return body.replaceChildren(h("p", null, found.sentence));
    const { columns, rows } = found.preview, wanted = `${from}_without_match`.replace(/[^A-Za-z0-9 _-]+/g, "_").slice(0, 60);
    let free = wanted;
    for (let i = 2; app.view.tables[free]; i++) free = `${wanted}_${i}`;
    const name = input(free, { maxlength: 64, required: true });
    body.replaceChildren(form("Keep as a table", async (tellStage) => {
      const kept = await app.run("save_alone", { ...asked, name: name.value }, `Save ${name.value}`, { say: tellStage, at: app.address("data", { table: name.value }) });
      if (!kept) return;
      node.close();
      toast(`Saved ${kept.table} with ${plural(kept.rows, "row")}.`, false, app.address("data", { table: kept.table }));
      app.menu();
    }, h("p", { class: "lead" }, found.sentence),
    table(columns.map((key) => ({ key, label: key, num: rows.some((r) => typeof r[key] === "number") })), rows, { label: `Rows of ${from} without a match` }),
    found.rows > rows.length && h("p", null, h("small", null, `The first ${num(rows.length)} of ${num(found.rows)} rows. The table gets all of them.`)), field("Table name", name)));
  };
  app.run("alone", { ...asked, rows: SHOWN }, `Rows of ${from} without a match`, { always: true, say }).then((found) => found && draw(found), (error) => body.replaceChildren(problem(error)));
}

/** Names without a match beside those that are nearly the same. Nothing is ticked before. `use` gets all pairs. */
export function openNearly(app, asked, link, use) {
  const body = h("div", { class: "form" }), node = dialog("Nearly the same names", body, [closer()]);
  body.closest("dialog").classList.add("large");
  const say = (text) => body.replaceChildren(...(text ? [h("p", { class: "stage", role: "status" }, `${text}…`)] : []));
  const ask = async (more = {}) => {
    try {
      const found = await app.run("suggest_names", { ...asked, ...more }, "Look for nearly the same names", { always: true, say });
      if (found) found.asks ? wait(found, more) : draw(found, more);
    } catch (error) {
      if (!/with `column`/.test(error.message)) return body.replaceChildren(problem(error));
      const texts = link.on.map(([a]) => a);
      body.replaceChildren(field("Which names", select([["", "Choose…"], ...texts], "", (column) => column && ask({ ...more, column })), "The rows are matched on several columns."));
    }
  };
  const wait = (found, more) => body.replaceChildren(h("p", null, `${plural(found.values, "name")} of ${found.table} ${found.values === 1 ? "has" : "have"} no match. Comparing takes about ${plural(found.asks.seconds, "second")} or longer.`),
    h("div", { class: "row" }, button("Compare them", () => ask({ ...more, accept_time: true }), "main")));
  const draw = (found, more) => {
    const picked = new Map(), column = found.column[0], go = () => body.querySelector("button.main");
    const count = () => {
      if (go()) go().textContent = picked.size ? `Match ${plural(picked.size, "name")}` : "Match them";
    };
    const pick = (value, to) => {
      to ? picked.set(value, to) : picked.delete(value);
      count();
    };
    const rowsOf = (p) => [h("b", null, p.value), ` (${plural(p.rows, "row")})`];
    const sure = found.pairs.filter((p) => p.to), unsure = found.pairs.filter((p) => !p.to), id = `names-${Date.now()}`;
    const hand = found.without.slice(0, BY_HAND).map((p) => field(`${p.value} (${plural(p.rows, "row")})`, input("", { list: id, onchange: (e) => {
      const known = found.choices.includes(e.target.value.trim());
      e.target.setCustomValidity(known || !e.target.value.trim() ? "" : `${found.other} has no such name.`);
      pick(p.value, known && e.target.value.trim());
      e.target.reportValidity();
    } })));
    const parts = [
      h("p", { class: "lead" }, found.pairs.length ? `Are these the same? ${plural(found.pairs.length, "name")} of ${found.table} ${found.pairs.length === 1 ? "is" : "are"} close to one in ${found.other}.` : `No name in ${found.other} is close to the ${plural(found.values, "name")} without a match.`),
      sure.length > 0 && h("div", { class: "form" }, sure.map((p) => tick([...rowsOf(p), " is perhaps ", h("b", null, p.to)], checkbox(false, { onchange: (e) => pick(p.value, e.target.checked && p.to) })))),
      unsure.length > 0 && [h("h3", null, "Two or more are as close"), unsure.map((p) => field(rowsOf(p), select([["", "None of them"], ...p.candidates.map((c) => c.value)], "", (to) => pick(p.value, to))))],
      hand.length > 0 && fold(`Pair ${hand.length < found.without.length ? `the ${BY_HAND} most common of ` : ""}${plural(found.without.length, "other name")} by hand`, h("datalist", { id }, found.choices.map((value) => h("option", { value }))), hand),
      found.more > 0 && h("p", null, h("small", null, `${num(found.more)} more names are not shown. Match these first, then look again.`)),
      (more.spelling ?? "normal") === "normal" && button("Also look for more typing errors", () => ask({ ...more, spelling: "loose" }), "text"),
    ].flat();
    if (!found.values) return body.replaceChildren(empty("Every name finds a match"));
    body.replaceChildren(form("Match them", () => {
      if (!picked.size) return body.querySelector("form .go")?.before(notice("warn", "Tick the pairs that are the same."));
      use({ ...link.same, [column]: { ...link.same?.[column], ...Object.fromEntries(picked) } });
      node.close();
      toast(`${plural(picked.size, "name")} matched. Your tables stay as they are.`);
    }, ...parts));
  };
  ask();
}

/** The pairs of names that somebody agreed to, each with a way to take it back. */
export function pairedNames(same, use) {
  const all = Object.entries(same).flatMap(([column, names]) => Object.entries(names).map(([here, there]) => ({ column, here, there })));
  const without = ({ column, here }) => {
    const names = Object.fromEntries(Object.entries(same[column]).filter(([k]) => k !== here));
    const left = Object.fromEntries(Object.entries({ ...same, [column]: names }).filter(([, v]) => Object.keys(v).length));
    return Object.keys(left).length ? left : null;
  };
  return fold(`${plural(all.length, "name")} matched by hand`, all.map((p) => h("div", { class: "row" }, h("span", null, `${p.here} is ${p.there}`), button("Remove", () => use(without(p)), "text", { "aria-label": `Remove ${p.here}` }))));
}
