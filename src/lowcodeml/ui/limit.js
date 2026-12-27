// How many rows somebody can handle, and what a model would find among them: the control on a run, and the choice in the form.
import { button, field, h, input, num, pct, problem, table } from "./core.js";
import { chart, lines } from "./charts.js";

const RARE = 0.05; // as in rare.py
const FEW = 20;

/** What to know about an outcome that few rows have. counts: rows per outcome. Null when none is rare. */
export function rareWords(counts) {
  const all = Object.values(counts).reduce((a, b) => a + b, 0), found = Object.entries(counts).filter(([, n]) => n / all < RARE).sort((a, b) => a[1] - b[1]);
  if (!all || !found.length || Object.keys(counts).length < 2) return null;
  const [label, n] = found[0], most = Math.max(...Object.values(counts)), common = Object.keys(counts).find((k) => counts[k] === most);
  return `"${label}" is rare: ${num(n)} of ${num(all)} rows (${pct(n / all)}). Always saying "${common}" is right for ${pct(most / all)}, so accuracy says little.`;
}

/** The share in "20/1000", or in a number. */
export const shareOf = (handle) => (handle == null ? undefined : String(handle).split("/").map(Number).reduce((a, b) => a / b));

/** The field for the rows that can be handled, out of every 1,000. */
export const handleField = (share, hint) => {
  const box = input(share ? +(1000 * share).toPrecision(4) : 20, { type: "number", min: 0.1, max: 999, step: "any" });
  return { box, node: field("Rows you can handle, out of every 1,000", box, hint), get value() { return `${box.value}/1000`; } };
};

/** The points of the pictures. With weights of the rows, the shares are of what the rows stand for. */
const pointsOf = (line, at) => line.called.map((c, i) => (line.handled ? { handled: line.handled[i], found: line.caught[i], right: line.right[i] } : { handled: c / at.rows, found: line.found[i] / at.yes, right: line.found[i] / c }));

/** The part of a run that follows the rows somebody can handle. `use` gets the share, to train with this limit. */
export function limitPart(app, run, keep, use) {
  const line = run.curves.handle, start = run.handled, code = (run.spec.labels ?? run.spec.classes)[1], yes = run.codes?.[run.spec.target]?.names[code] ?? code;
  const rare = run.curves.prevalence < RARE, chosen = run.spec.handle != null;
  const said = h("b", { "aria-live": "polite" }), wrong = h("div", { role: "alert" }), right = h("div"), pictures = h("div", { class: "form" });
  const box = input("", { type: "number", min: 0.1, max: 999, step: "any" }), from = input("", { type: "number", min: 0.01, max: 99.99, step: "any" }), next = button("Use this limit…", () => use(box.value), "text");
  let turn = 0, wait = 0;

  const draw = (at) => {
    // The one that was not typed follows the other.
    if (document.activeElement !== from) from.value = +(100 * at.threshold).toPrecision(3);
    if (document.activeElement !== box) box.value = +(1000 * at.share).toPrecision(3);
    said.textContent = `You would handle ${num(at.called)} of ${num(at.rows)} rows, find ${num(at.found)} of the ${num(at.yes)} with "${yes}", and ${num(at.false)} would be false alarms.${at.weighted ? ` By weight, that is ${pct(at.share)} of all and ${pct(at.caught)} of "${yes}".` : ""}`;
    right.replaceChildren(h("h4", null, `Right and wrong from ${pct(at.threshold, at.threshold < 0.1 ? 1 : 0)}`), table([{ key: "a", label: "What happened", head: true }, { key: "yes", label: `Predicted ${yes}`, num: true }, { key: "no", label: `Predicted not ${yes}`, num: true }],
      [{ a: `Really ${yes}`, yes: at.found, no: at.yes - at.found }, { a: `Really not ${yes}`, yes: at.false, no: at.rows - at.yes - at.false }], { label: "Right and wrong answers" }));
    const share = at.share, found = at.weighted ? at.caught : at.found / at.yes, points = pointsOf(line, at), usual = points.at(-1).right;
    const data = { columns: [{ key: "handled", label: "Share handled", num: true }, { key: "found", label: "Share found", num: true }, { key: "right", label: "Right among them", num: true }], rows: points };
    const gain = "Share found against share handled", pure = "How pure the top of the list is", about = `At the mark: ${said.textContent}`;
    const first = chart({ title: gain, keep: keep(gain, about), data, note: "Rows with the highest chances come first. The steeper the start, the more is found with little work.",
      svg: lines(gain, [{ name: "Found", tone: "--c1", points: [{ handled: 0, found: 0 }, ...points].map((p) => ({ x: p.handled, y: p.found, said: pct(p.found) })) }], { x: "Share of the rows you handle", y: `Share of "${yes}" found`, head: (v) => `${pct(v)} of the rows handled` }, { x: share, text: `you: ${pct(share)}` }) });
    const second = chart({ title: pure, keep: keep(pure, about), data, note: `Precision against recall: of the rows that get "${yes}", the share that is right, by how much of "${yes}" is found. Without a model it would be ${pct(usual)} everywhere.`,
      svg: lines(pure, [{ name: "Right among them", tone: "--c1", points: points.map((p) => ({ x: p.found, y: p.right, said: pct(p.right) })) }], { x: `Share of "${yes}" found`, y: "Share that is right", head: (v) => `${pct(v)} of "${yes}" found` }, { x: found, text: `you: ${pct(found)}` }) });
    const parts = [[gain, first], [pure, second]].map(([title, one]) => h("div", { class: "form" }, h("h4", null, title), one));
    pictures.replaceChildren(...(rare ? parts.toReversed() : parts));
  };
  const ask = async (asked) => {
    const mine = ++turn;
    try {
      const at = await app.act("limit", { run_id: run.id, ...asked });
      if (mine !== turn) return;
      wrong.replaceChildren();
      draw(at);
    } catch (error) {
      if (mine === turn) wrong.replaceChildren(problem(error));
    }
  };
  for (const [one, asked] of [[box, () => ({ handle: `${box.value}/1000` })], [from, () => ({ threshold: from.value / 100 })]])
    one.addEventListener("input", () => {
      clearTimeout(wait);
      if (one.value) wait = setTimeout(() => ask(asked()), 200);
    });
  // A rare outcome seldom reaches the usual limit, so the first look is at the 1% with the highest chances.
  draw(start);
  if (rare && !chosen) ask({ handle: "10/1000" });
  return ["Rows you can handle", [h("div", { class: "two" }, field("Rows you can handle, out of every 1,000", box, "The rows with the highest chances come first."), field("Or say yes from this chance, in %", from, "Each of the two follows the other.")), wrong, h("p", null, said), h("div", null, next), right,
    h("small", null, `Counted on validation rows. ${num(start.yes)} of them are "${yes}"${start.yes < FEW ? ", so few that these numbers are rough" : ""}. This run says yes from ${pct(run.spec.threshold)}. The best F1 is at ${pct(run.suggested_threshold)}.`), pictures]];
}
