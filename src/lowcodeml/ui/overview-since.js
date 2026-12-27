// The overview beside the one from before the rows changed: what is new, gone, changed or the same within chance.
// overview_again.py finds and words it from the two overviews that were kept.
import { button, fold, h, num, section, select, when } from "./core.js";

const WORDS = { changed: "Changed", new: "New", gone: "Gone", same: "The same within chance" };
const ORDER = Object.keys(WORDS);

const line = (app, name) => (one) => h("li", null, h("div", null, h("b", null, one.now && one.chart ? h("a", { href: app.address("explore", { table: name, q: "chart", ...one.chart }) }, one.now) : one.now ?? one.was),
  one.now && one.was && one.now !== one.was && h("small", null, `Before: ${one.was}`), one.why && h("small", null, one.why)));

/** Empty until the answer is there. Without an overview from before it stays empty. */
export function sincePart(app, name, params) {
  const holder = h("div", { role: "region", "aria-label": "Since the last overview", hidden: true });
  const load = async (against) => {
    const r = await app.act("overview_since", { ...params, ...(against && { against }) });
    if (!r || !holder.isConnected) return;
    const lists = ORDER.filter((s) => r.counts[s]).map((s) => {
      const items = h("ul", { class: "found" }, r.since.filter((one) => one.status === s).map(line(app, name)));
      return s === "same" ? fold(`${WORDS[s]} (${r.counts[s]})`, items) : [h("h3", null, WORDS[s]), items];
    });
    const pick = r.choice.length > 1 && h("label", { class: "beside" }, h("span", null, "Compare with"), select(r.choice.map((c) => [c.made_of, `${when(c.made)}, ${num(c.rows)} rows`]), r.before.made_of, load));
    const columns = [r.columns_new.length > 0 && `New columns: ${r.columns_new.join(", ")}.`, r.columns_gone.length > 0 && `Columns no longer there: ${r.columns_gone.join(", ")}.`].filter(Boolean).join(" ");
    const said = r.since.map((one) => ({ status: WORDS[one.status], now: one.now ?? "", was: one.was ?? "", why: one.why ?? "" }));
    const keep = button("Add to report", () => app.keep({ title: `What is different in ${name}`, table: name, text: r.words, columns: [{ key: "status", label: "Finding" }, { key: "now", label: "Now" }, { key: "was", label: "Before" }, { key: "why", label: "Why" }], rows: said, scope: `Overviews of ${when(r.before.made)} and ${when(r.after.made)}`, notes: r.notes }), "text", { "aria-label": "Add what is different to the report" });
    holder.replaceChildren(section("Since the last overview", keep, pick, h("p", null, r.words), columns && h("p", null, columns), ...lists.flat(), r.notes.map((n) => h("p", null, h("small", null, n)))));
    holder.hidden = false;
  };
  load().catch(() => {}); // the overview itself says what is wrong
  return holder;
}
