// What databases sent for one query: how many rows of how many, how much of it was needed, and when.
import { button, fold, h, num, plural, section, size, when } from "./core.js";

const about = (rows) => (rows < 1000 ? num(rows) : rows < 1e6 ? num(Number(rows.toPrecision(2))) : `${num(Number((rows / 1e6).toPrecision(2)))} million`);

/** One line per table: a bar for the share of its rows that came, and the same in words. */
function line(s) {
  const share = s.of ? Math.min(1, s.rows / s.of) : null;
  const words = [`${plural(s.rows, "row")}${s.of > s.rows ? ` of about ${about(s.of)}` : ""}`, s.columns.length < s.all_columns ? `${num(s.columns.length)} of ${plural(s.all_columns, "column")}` : plural(s.all_columns, "column"), size(s.bytes)];
  return h("li", null,
    h("div", { class: "sent-head" }, h("b", null, s.connection), h("span", null, s.version == null ? s.table : `${s.table}, version ${s.version}`), h("small", null, s.reused ? `kept since ${when(s.time)}` : `read in ${s.seconds < 0.1 ? "under 0.1" : num(s.seconds)} s`)),
    share !== null && h("div", { class: "sent-bar", "aria-hidden": "true" }, h("i", { style: { width: `${Math.max(100 * share, 0.5)}%` } })),
    h("div", null, words.join(", ")),
    s.sent && h("small", null, `Only rows where ${s.sent}.`),
    s.limit && h("small", null, `The first ${plural(s.limit, "row")} were enough for a look.`),
    s.here.length > 0 && h("small", null, `Checked here, after the rows came: ${s.here.join(", ")}.`),
    s.hidden > 0 && h("small", null, `${plural(s.hidden, "test row")} of its copy left out.`),
    fold("The query that the database got", h("pre", null, s.query)));
}

/** `again`: ask the databases once more, also for rows that are here already. */
export const sentBy = (sources, again) => section("What the databases sent", again && [button("Ask the databases again", again, "text")], h("ul", { class: "sent" }, sources.map(line)),
  again && sources.some((s) => s.reused) && h("p", null, h("small", null, "Rows that were read before are used again, so changes since then are missing here.")));
