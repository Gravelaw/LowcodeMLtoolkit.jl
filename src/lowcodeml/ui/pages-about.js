// Below a chart of one column: its blanks, odd values, the columns that go with it, and its last months. Below a chart
// of two: how strongly they go together, and whether that may be chance. The server works everything out (about.py).
import { button, facts, h, num, plural, section } from "./core.js";
import { openClean } from "./pages-quality.js";

/** The columns that a drawn chart is about: one, two, or none when it shows more than that. */
export function columnsShown(settings) {
  const shown = [settings.across, settings.up, settings.colour].filter(Boolean);
  if (!settings.across || settings.panels || settings.also || shown.length > 2 || shown.some((c) => c.includes(":"))) return null;
  return shown;
}

/** Fills itself in when the answer is there. A chart that is drawn meanwhile takes this one away. */
export function aboutPart(app, name, settings) {
  const shown = columnsShown(settings), node = h("div", { class: "says" });
  if (!shown) return null;
  const [column, second] = shown, params = { table: name, column, ...(second && { second }), ...(settings.where && { where: settings.where }) };
  const asked = app.run("about", params, `About ${shown.join(" and ")}`, { always: true });
  asked.then((r) => r && node.isConnected && node.replaceChildren(...[second ? two(app, name, r, settings, node.parentElement.querySelector("a[href*='q=relate'], a[href*='q=groups']")) : one(app, name, r, settings)].filter(Boolean))).catch(() => {}); // the chart itself says what is wrong
  return node;
}

function one(app, name, r, { where }) {
  const [column] = r.columns, to = (query) => app.address("explore", { table: name, ...query, ...(where && { where }) });
  const partners = r.with.map((k) => h("li", null, h("a", { href: to({ q: "chart", ...pairOf(app, name, k.column, column) }) }, k.column), ` ${k.word}, ${Math.abs(k.strength).toFixed(2)}`, k.inside && h("small", null, ` ${k.inside.text}`)));
  const said = [
    ["Blanks", r.blanks ? [r.blanks, " ", h("a", { href: app.address("data", { table: name, view: "clean", show: "blanks" }) }, "Where are the blanks?")] : "None."],
    r.odd.length > 0 && ["Odd values", [r.odd.join(" "), " ", button("Clean this column", () => openClean(app, name, [column]), "text")]],
    ["Goes with", partners.length ? h("ul", { class: "partners" }, partners) : r.note ?? (r.compared ? `Nothing beyond chance, among ${plural(r.compared, "column")}.` : "It is not compared with others.")],
    r.time && ["Lately", [r.time.text, " ", h("a", { href: to({ q: "chart", ...r.time.chart }) }, "See it over time")]],
  ];
  return section(`About ${column}`, null, facts(said), h("p", null, h("small", null, `Counted in ${r.scope.note}. Strengths go from 0 to 1. What goes together is not always a cause.`)));
}

/** Which of the two goes where, so that the chart of the two fits. */
function pairOf(app, name, other, column) {
  const { types } = app.view.tables[name], number = (c) => ["integer", "number", "amount", "amount_comma"].includes(types[c] ?? "number");
  if (number(column)) return { across: other, up: column };
  return number(other) ? { across: column, up: other } : { across: other, colour: column };
}

/** `tested`: the chart above has a link to the test already. */
function two(app, name, r, { where }, tested) {
  const [first, second] = r.columns, title = `Do ${first} and ${second} go together?`;
  if (!r.link) return r.note && section(title, null, h("p", null, r.note));
  const sure = `${r.word[0].toUpperCase()}${r.word.slice(1)}. `, scope = r.scope.note;
  const keep = () => app.keep({ title, table: name, text: `${r.text} ${sure}`.trim(), scope, method: `Strength ${r.hint}, from 0 to 1.`, notes: r.inside ? [r.inside.text] : [] });
  return section(title, button("Add to report", keep, "text"), h("p", { class: "lead" }, r.text), h("p", null, h("b", null, sure), h("small", null, `Strength ${r.hint}, from 0 to 1. ${num(r.rows)} rows have both.`)), r.inside && h("p", null, r.inside.text),
    !tested && h("p", null, h("a", { href: app.address("explore", { table: name, ...r.test, ...(where && { where }) }) }, "Test whether it is real")));
}
