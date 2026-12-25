// Report: the results someone chose to keep, a comment on each, and one HTML file to send.
import { button, del, empty, field, fold, form, get, h, input, kept, num, plural, put, save, section, split, table, toast, url } from "./core.js";
import { drawn, enliven } from "./chart-file.js";
import { describeStep } from "./pages-clean.js";

const imageOf = (f) => drawn(f.image, f.title);

const liveImage = (f) => {
  const svg = imageOf(f);
  if (svg) enliven(svg);
  return svg;
};

export async function reportPage(app) {
  const findings = await get(`${app.home()}/findings`);
  if (!findings.length) return { title: "Report", body: empty("Your report is empty", h("p", null, "Press “Add to report” on a chart or a test in ", h("a", { href: app.address("explore") }, "Explore"), " to keep it here.")) };
  const { title, summary } = kept(["report", app.id], () => ({ title: input(`${app.id}: findings`), summary: h("textarea", { rows: 5 }) }));
  return {
    title: "Report",
    about: "The results you kept, with your comments, as one file to send.",
    body: split(form("Save as HTML", async () => {
      const tests = await app.act("test_log", {});
      save(new Blob([buildReport(app, title.value, summary.value, await get(`${app.home()}/findings`), tests)], { type: "text/html" }), `${title.value.replace(/[^\w -]+/g, "").trim() || "report"}.html`);
      toast("Report saved to your downloads.");
    }, field("Title", title), field("Summary", summary, "For people who read nothing else."), h("small", null, "One file that opens in any browser, works offline and prints to PDF.")),
    findings.map((f) => {
      const comment = h("textarea", { rows: 2, onchange: async () => {
        f.comment = comment.value;
        await put(`${app.home()}/findings/${url(f.id)}`, f).then(() => toast("Comment saved."), (error) => toast(error.message, true));
      } }, f.comment ?? "");
      return section(f.title, button("Remove", async () => {
        await del(`${app.home()}/findings/${url(f.id)}`);
        app.reload();
      }, "text", { "aria-label": `Remove ${f.title}` }), h("p", null, f.text), h("p", null, h("small", null, [f.table, f.scope].filter(Boolean).join(": "))), f.image && liveImage(f),
      f.rows && fold(f.rows_total > f.rows.length ? `Numbers, the first ${num(f.rows.length)} of ${num(f.rows_total)} rows` : "Numbers", table(f.columns, f.rows)), h("div", { style: { "max-width": "640px" } }, field("Your comment", comment, "Saved when you leave the box.")));
    })),
  };
}

const REPORT_STYLE = "body{font:15px/1.55 system-ui,sans-serif;color:#152024;max-width:760px;margin:32px auto;padding:0 16px}h1{font-size:26px}h2{font-size:18px;margin-top:36px}table{border-collapse:collapse;font-size:13px}td,th{border-bottom:1px solid #d3dadd;padding:4px 10px 4px 0;text-align:left}.s{color:#4e5d64;font-size:13px}svg{display:block;max-width:100%;height:auto}.kept-tip{position:fixed;background:#152024;color:#fff;padding:6px 10px;border-radius:8px;font-size:12px;white-space:pre-line;max-width:300px;pointer-events:none}[hidden]{display:none}@media print{.kept-tip{display:none}}pre{background:#f1f4f5;padding:10px;white-space:pre-wrap;font-size:12px}section{break-inside:avoid}";
// In a mail program that stops scripts, the charts stay readable and the browser still shows the values.
const LIVE = `const enliven = ${enliven};\nfor (const svg of document.querySelectorAll("svg.kept")) enliven(svg);`;
export function buildReport(app, title, summary, findings, tests) {
  const page = document.implementation.createHTMLDocument(title);
  page.documentElement.lang = "en";
  page.head.append(h("meta", { charset: "utf-8" }));
  const small = (text) => h("p", { class: "s" }, text);
  const sources = Object.entries(app.view.tables).map(([name, t]) => ({ name, file: t.source.name, rows: t.rows, steps: t.steps.map((s) => describeStep(s, true)).join("; ") || "none", sha256: t.source.sha256.slice(0, 16) }));
  const show = (v) => (v == null ? "" : typeof v === "number" ? num(v) : typeof v === "boolean" ? (v ? "yes" : "no") : String(v));
  const grid = (columns, rows) => h("table", null, h("tr", null, columns.map((c) => h("th", null, c.label ?? c.key))), rows.map((r) => h("tr", null, columns.map((c) => h("td", null, show(r[c.key]))))));
  const numbers = (f) => (f.rows.length <= 15 ? grid(f.columns, f.rows) : h("details", null, h("summary", null, `Numbers (${f.rows.length > 200 ? `the first 200 of ${num(f.rows_total ?? f.rows.length)} rows` : plural(f.rows.length, "row")})`), grid(f.columns, f.rows.slice(0, 200))));
  const different = tests.filter((t) => t.repeat_of == null).length;
  page.body.append(h("h1", null, title), small(`Made ${new Date().toLocaleDateString([], { dateStyle: "long" })} with Ithax-ML ${app.info.version}.`), ...(summary.trim() ? [h("p", null, summary)] : []),
    ...findings.map((f) => h("section", null, h("h2", null, f.title), h("p", null, f.text), f.comment && h("p", null, f.comment), f.image && imageOf(f), f.rows && numbers(f),
      f.notes?.length > 0 && small(`Read with care: ${f.notes.join(" ")}`), small([f.table && `Table ${f.table}`, f.scope, f.method].filter(Boolean).join(". ")),
      f.code && h("details", null, h("summary", null, "Code to repeat it"), h("pre", null, f.code)))),
    h("h2", null, "Data and tests"), grid([{ key: "name", label: "Table" }, { key: "file", label: "File" }, { key: "rows", label: "Rows in the file" }, { key: "steps", label: "Steps" }, { key: "sha256", label: "SHA-256 starts with" }], sources),
    small(`${plural(different, "statistical test")} ${different === 1 ? "was" : "were"} run in this project, including any not shown here.`));
  // The style goes in as text: this app's own content policy refuses style elements, even in a page it only writes.
  return `<!doctype html>\n${page.documentElement.outerHTML.replace("</head>", `<style>${REPORT_STYLE}</style></head>`).replace("</body>", () => `<script>${LIVE}</script></body>`)}`;
}
