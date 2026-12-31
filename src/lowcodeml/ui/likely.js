// Likely classes: every class that is still likely for a row, so that the real one is among them as often as was asked.
import { brief } from "./columns.js";
import { field, inTen, num, pct, select } from "./core.js";
import { bars } from "./charts.js";

/** The choice for a new run. `read()` gives the setting as the engine wants it. */
export function likelyChoice(spec) {
  const own = spec?.range, shares = [...new Set([0.8, 0.9, 0.95, 0.99, ...(own ? [own.share] : [])])].sort();
  const share = select([["off", "Only the answer"], ...shares.map((v) => [v, `All that are likely: ${inTen(v)} hold the real one`])], own?.share ?? "off");
  return { node: field("Likely classes", share, "A row gets one class when the model is sure, and several when it is not."), read: () => (share.value === "off" ? {} : { range: Number(share.value) }) };
}

/** How many rows have one likely class, two and more. */
export function likelyPart(run, keep) {
  const r = run.range, title = "How many classes are likely?", held = r.inside == null ? "" : ` The likely classes held the real one for ${pct(r.inside)} of the validation rows.`;
  const text = `They should hold it for ${pct(r.share, 0)} of the rows of each class.${held}${r.few ? ` ${brief(r.few)} had too few rows for a limit of ${r.few.length === 1 ? "its" : "their"} own.` : ""}`;
  const rows = r.sizes.map((share, i) => ({ many: i + 1, share }));
  return [title, { keep: keep(title, text), svg: bars(title, rows.map((x) => ({ label: x.many === 1 ? "1 class" : `${x.many} classes`, value: x.share, tip: `${pct(x.share)} of ${num(r.rows)} rows` })), { format: (v) => pct(v, 0) }), note: `Share of the validation rows. ${text}`,
    data: { columns: [{ key: "many", label: "Likely classes", num: true }, { key: "share", label: "Share of the rows", num: true, render: (x) => pct(x.share) }], rows } }];
}
