// Report: the results someone chose to keep, a comment on each, and one HTML file to send.
import { button, copyText, del, empty, field, fold, form, get, h, input, num, pText, plural, precision, put, save, section, split, table, toast, url } from "./core.js";
import { drawn, enliven } from "./chart-file.js";
import { describeStep } from "./pages-clean.js";

const imageOf = (f) => drawn(f.image, f.title);

const liveImage = (f) => {
  const svg = imageOf(f);
  if (svg) enliven(svg);
  return svg;
};

/** Words that were typed and are not saved yet, by box. They outlast a page that is drawn again. */
const typed = new Map();
export const unsavedWords = () => typed.size > 0;
let saving = Promise.resolve();
/** A box whose words are saved when somebody leaves it. */
function saved(box, key, before, keep) {
  const name = JSON.stringify(key);
  box.value = typed.get(name) ?? before;
  box.addEventListener("input", () => (box.value === before ? typed.delete(name) : typed.set(name, box.value)));
  box.addEventListener("focusout", () => {
    const now = box.value;
    if (!typed.has(name)) return;
    // One after the other: an earlier save that is slow would otherwise undo a later one.
    saving = saving.then(() => keep(now)).then(() => {
      before = now;
      if (typed.get(name) === now) typed.delete(name);
      toast("Saved.");
    }, (error) => toast(error.message, true));
  });
  return box;
}

/** Where a result comes from: the tables as they were, the rows it used and the method. */
function sourceOf(f) {
  const made = Object.entries(f.made ?? {}).map(([name, { rows, steps, made_blank: blank = {} }]) => `Table ${name}${rows == null ? "" : ` with ${plural(rows, "row")}`}, ${steps.length ? `after these steps: ${steps.join("; ")}` : "without cleaning steps"}${Object.keys(blank).length ? `. Accepted as blanks at the import: ${Object.entries(blank).map(([c, n]) => `${c}, ${plural(n, "value")}`).join("; ")}` : ""}`);
  // "all 420 rows" says nothing new beside a table with 420 rows.
  const all = Object.entries(f.made ?? {}).flatMap(([name, { rows }]) => (rows == null ? [] : [`all ${plural(rows, "row")}`, `${name}: all ${plural(rows, "row")}`]));
  const scope = (f.scope ?? "").split("; ").filter((one) => one && !all.includes(one)).join("; ");
  return [...(made.length ? made : [f.table && `Table ${f.table}`]), /^(all|rows|the) /.test(scope) ? scope[0].toUpperCase() + scope.slice(1) : scope, f.method].filter(Boolean).map((one) => one.replace(/[.]$/, "")).join(". ") + ".";
}
// Results that were kept earlier name a button that a reader of the file does not have.
const careful = (f) => f.notes?.length > 0 && `Read with care: ${f.notes.join(" ").replaceAll(" 'Clean this table' can repair it.", "")}`;

export async function reportPage(app) {
  const home = app.home(), [findings, words] = await Promise.all([get(`${home}/findings`), get(`${home}/report`)]);
  if (!findings.length) return { title: "Report", body: empty("Your report is empty", h("p", null, "Press “Add to report” on a chart or a test in ", h("a", { href: app.address("explore") }, "Explore"), " to keep it here.")) };
  const title = input(), summary = h("textarea", { rows: 5 }), keep = () => put(`${home}/report`, { title: title.value, summary: summary.value });
  saved(title, [app.id, "title"], words.title || `${app.id}: findings`, keep);
  saved(summary, [app.id, "summary"], words.summary ?? "", keep);
  const small = (text) => text && h("p", null, h("small", null, text));
  const numbers = (f) => f.rows && fold(f.rows_total > f.rows.length ? `Numbers, the first ${num(f.rows.length)} of ${num(f.rows_total)} rows` : "Numbers", table(f.columns, f.rows));
  return {
    title: "Report",
    about: "The results you kept, with your comments, as one file to send.",
    body: split(form("Save as HTML", async () => {
      await saving;
      const [tests, now] = await Promise.all([app.act("test_log", {}), get(`${home}/findings`)]);
      save(new Blob([await buildReport(app, title.value, summary.value, now, tests)], { type: "text/html" }), `${title.value.replace(/[^\w -]+/g, "").trim() || "report"}.html`);
      toast("Report saved to your downloads.");
    }, field("Title", title), field("Summary", summary, "For people who read nothing else."), h("small", null, "Both are saved when you leave the box. The file opens in any browser, works offline and prints to PDF.")),
    findings.map((f, place) => {
      const comment = saved(h("textarea", { rows: 2 }), [app.id, f.id], f.comment ?? "", (now) => {
        f.comment = now;
        return put(`${home}/findings/${url(f.id)}`, f);
      });
      return section(f.title, button("Remove", () => remove(app, f, place), "text", { "aria-label": `Remove ${f.title}` }), f.changed && h("p", { class: "warn" }, f.changed), h("p", null, f.text), careful(f) && h("p", { class: "warn" }, careful(f)), f.image && liveImage(f), small(f.note), numbers(f),
        (f.more ?? []).map((part) => h("div", { class: "form" }, h("h3", null, part.title), part.image && liveImage(part), small(part.note), numbers(part))),
        small(sourceOf(f)), f.code && fold("Code to repeat it", h("pre", null, f.code), h("p", null, button("Copy code", () => copyText(f.code), "text"))),
        h("div", { style: { "max-width": "640px" } }, field("Your comment", comment, "Saved when you leave the box.")));
    })),
  };
}

async function remove(app, f, place) {
  const home = app.home(), id = app.id, address = `${home}/findings/${url(f.id)}`;
  await saving; // the comment, or it would arrive after the result is gone and bring it back
  await del(address);
  toast("Removed from the report.", false, { words: "Undo", act: async () => {
    const { count } = await put(`${address}?at=${place}`, f);
    if (app.id !== id) return;
    app.view.findings = count;
    app.page === "report" ? app.reload() : app.menu();
  } });
  app.reload();
}

// ---- the file

const REPORT_STYLE = `
:root{color-scheme:light;--ink:#0f262d;--soft:#4f666d;--line:#dbe4e5;--tint:#edf2f2;--accent:#0b6a7d;--side:#0e3038;--gold:#f2b134}
*{box-sizing:border-box}
[hidden]{display:none}
body{margin:0;background:#fff;color:var(--ink);font:16px/1.6 "Hanken Grotesk",system-ui,"Segoe UI",sans-serif;font-variant-numeric:tabular-nums}
h1,h2,h3,p,ol,dl{margin:0}
h1,h2,h3{line-height:1.25;text-wrap:balance;overflow-wrap:anywhere;break-after:avoid}
h1{max-width:24ch;font-size:clamp(28px,5vw,42px);letter-spacing:-.02em;line-height:1.1}
h2{font-size:22px;letter-spacing:-.01em}
h3{font-size:16px}
p{max-width:68ch;overflow-wrap:anywhere}
header{padding:44px 0 40px;background:var(--side);color:#fff}
header>div,.body{width:min(1080px,100% - 40px);margin:0 auto}
.by{display:flex;gap:10px;align-items:center;margin-bottom:28px;color:#c6d9dc;font-size:14px}
.mark{display:flex;gap:3px;align-items:flex-end;height:18px}
.mark i{width:5px;height:18px;background:var(--gold);border-radius:1px}
.mark i:first-child{height:9px}
.mark i:last-child{height:13px}
.body{display:grid;gap:0 56px;padding:40px 0 72px}
main{min-width:0}
main>*+*{margin-top:44px;padding-top:44px;border-top:1px solid var(--line)}
.lead{font-size:20px;line-height:1.5;white-space:pre-line}
nav{margin-bottom:40px;font-size:14px;line-height:1.4}
nav h2{margin-bottom:8px;font-size:14px;letter-spacing:0}
nav ol{padding:0;list-style:none}
nav a{display:block;padding:5px 0;color:var(--soft);text-decoration:none;overflow-wrap:anywhere}
a:hover{color:var(--accent);text-decoration:underline}
a:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
section>*+*,.part>*+*{margin-top:16px}
.part{margin-top:28px}
.changed,.care{color:#704700}
.changed{font-weight:600}
.comment{padding:14px 18px;background:var(--tint);border-radius:10px;white-space:pre-line}
.comment b{display:block;color:var(--soft);font-size:13px}
.s{color:var(--soft);font-size:14px;line-height:1.5}
.wide{overflow-x:auto}
table{border-collapse:collapse;font-size:14px;line-height:1.4}
th,td{padding:6px 20px 6px 0;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--soft);font-weight:600;vertical-align:bottom}
thead th{border-bottom-color:#74898f}
.n{text-align:right;white-space:nowrap}
tr>:last-child{padding-right:0}
td.long{min-width:14em;overflow-wrap:anywhere}
summary{color:var(--accent);font-size:14px;font-weight:600;cursor:pointer}
details>:not(summary){margin-top:10px}
pre{margin:0;padding:14px 18px;background:var(--tint);border-radius:10px;font-size:13px;line-height:1.5;white-space:pre-wrap;overflow-wrap:anywhere}
.kept{display:block;width:100%;max-width:680px;height:auto}
.kept,.kept text{font-family:inherit}
.kept-tip{position:fixed;max-width:300px;padding:6px 10px;background:var(--ink);border-radius:8px;color:#fff;font-size:13px;line-height:1.4;white-space:pre-line;pointer-events:none}
@media(width>=1000px){.with-list{grid-template-columns:220px minmax(0,1fr)}.with-list nav{position:sticky;top:28px;align-self:start;max-height:calc(100vh - 56px);overflow:auto}}
@page{margin:18mm 16mm}
@media print{body{font-size:10.5pt}header{padding:0 0 18px;background:none;border-bottom:2px solid var(--ink);color:var(--ink)}header>div,.body{width:100%}.by{margin-bottom:14px;color:var(--soft)}.mark i{print-color-adjust:exact;-webkit-print-color-adjust:exact}.body{display:block;padding:20px 0 0}nav{margin-bottom:24px}nav a{padding:2px 0}h1{font-size:26pt}h2{font-size:15pt}.lead{font-size:13pt}.s,summary,table,nav{font-size:9pt}main>*+*{margin-top:22px;padding-top:22px}.comment,pre{border:1px solid var(--line)}.comment,.kept,tr{break-inside:avoid}thead{display:table-header-group}h2+p,h2+p+p:has(+.wide),h3+p,.care,p:has(+.kept){break-after:avoid}th,td{padding-right:12px;overflow-wrap:break-word}.many :is(th,td){overflow-wrap:anywhere}.wide{overflow:visible}.kept{max-width:150mm}.kept-tip{display:none}}
`;
// In a mail program that stops scripts, the charts stay readable and the browser still shows the values.
const LIVE = `const enliven = ${enliven};\nfor (const svg of document.querySelectorAll("svg.kept")) enliven(svg);`;
const FONTS = [["latin-ext", "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF"], ["latin", "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"]];
/** The font of the app as part of the file, so that it also looks right without the app. */
async function fonts() {
  const faces = await Promise.all(FONTS.map(async ([name, range]) => {
    const file = await (await fetch(`fonts/hanken-grotesk-${name}.woff2`)).blob(), reader = new FileReader();
    const data = await new Promise((done, fail) => {
      reader.onload = () => done(reader.result.slice(reader.result.indexOf(",") + 1));
      reader.onerror = () => fail(reader.error);
      reader.readAsDataURL(file);
    });
    return `@font-face{font-family:"Hanken Grotesk";src:url(data:font/woff2;base64,${data}) format("woff2");font-weight:100 900;unicode-range:${range}}`;
  }));
  return faces.join("\n");
}

const show = (v, words) => (v == null ? "" : typeof v === "number" ? (words ? words(v) : Number.isInteger(v) ? String(v) : num(v)) : typeof v === "boolean" ? (v ? "yes" : "no") : String(v));
function grid(columns, rows) {
  const kind = (c) => (c.num ? "n" : rows.some((r) => String(r[c.key] ?? "").length > 40) ? "long" : null);
  const words = new Map(columns.map((c) => [c, c.num && precision(rows.map((r) => r[c.key]), String(c.label ?? c.key))]));
  const line = (tag, words) => h("tr", null, columns.map((c) => h(tag, { class: kind(c) }, words(c))));
  return h("div", { class: columns.length > 8 ? "wide many" : "wide" }, h("table", null, h("thead", null, line("th", (c) => c.label ?? c.key)), h("tbody", null, rows.map((r) => line("td", (c) => show(r[c.key], words.get(c)))))));
}
/** A long table is folded. */
const folded = (words, columns, rows) => (rows.length <= 15 ? grid(columns, rows) : h("details", null, h("summary", null, words), grid(columns, rows)));
const numbersOf = ({ columns, rows, rows_total: total = rows.length }) => {
  const shown = Math.min(rows.length, 200);
  return [folded(`Numbers (${total > shown ? `the first ${num(shown)} of ${num(total)} rows` : plural(shown, "row")})`, columns, rows.slice(0, shown)), shown <= 15 && total > shown && h("p", { class: "s" }, `The first ${num(shown)} of ${num(total)} rows.`)];
};

export async function buildReport(app, title, summary, findings, tests) {
  const page = document.implementation.createHTMLDocument(title);
  page.documentElement.lang = "en";
  page.head.append(h("meta", { charset: "utf-8" }), h("meta", { name: "viewport", content: "width=device-width" }));
  const small = (text) => text && h("p", { class: "s" }, text), long = findings.length > 2;
  const result = (f, i) => h("section", { id: `result-${i + 1}` }, h("h2", null, f.title), f.changed && h("p", { class: "changed" }, f.changed), f.text && h("p", null, f.text), f.comment?.trim() && h("div", { class: "comment" }, h("b", null, "Comment"), f.comment.trim()),
    careful(f) && h("p", { class: "care" }, careful(f)), f.image && imageOf(f), small(f.note), f.rows && numbersOf(f),
    (f.more ?? []).map((part) => h("div", { class: "part" }, h("h3", null, part.title), part.image && imageOf(part), small(part.note), part.rows && numbersOf(part))),
    small(sourceOf(f)), f.code && h("details", null, h("summary", null, "Code to repeat it"), h("pre", null, f.code)));
  const sources = Object.entries(app.view.tables).map(([name, t]) => ({ name, file: t.source.name, before: t.original.rows, rows: t.rows, steps: t.steps.map((s) => describeStep(s, true)).join("; ") || "none", sha256: t.source.sha256.slice(0, 16) }));
  const asked = tests.filter((t) => t.repeat_of == null).map((t) => ({ ...t, asked: Object.entries(t.variables).filter(([, v]) => v != null).map(([k, v]) => `${k}: ${v}`).join(", "), p: pText(t.p), p_holm: pText(t.p_holm) }));
  page.body.append(
    h("header", null, h("div", null, h("div", { class: "by" }, h("span", { class: "mark", "aria-hidden": "true" }, h("i"), h("i"), h("i")), `${new Date().toLocaleDateString("en-GB", { dateStyle: "long" })}, made with Ithax-ML ${app.info.version}`), h("h1", null, title))),
    h("div", { class: long ? "body with-list" : "body" },
      long && h("nav", { "aria-label": "Contents" }, h("h2", null, "Contents"), h("ol", null, findings.map((f, i) => h("li", null, h("a", { href: `#result-${i + 1}` }, f.title))), h("li", null, h("a", { href: "#data" }, "Data and tests")))),
      h("main", null, summary.trim() && h("p", { class: "lead" }, summary.trim()), findings.map(result),
        h("section", { id: "data" }, h("h2", null, "Data and tests"), h("p", null, "The tables of the project on the day of this report."),
          grid([{ key: "name", label: "Table" }, { key: "file", label: "Made from" }, { key: "before", label: "Rows at first", num: true }, { key: "rows", label: "Rows now", num: true }, { key: "steps", label: "Steps" }, { key: "sha256", label: "SHA-256 starts with" }], sources),
          h("p", null, !asked.length ? "No statistical test was run in this project." : `${plural(asked.length, "statistical test")} ${asked.length === 1 ? "was" : "were"} run in this project, including any not shown above. About 1 in 20 tests looks unusual by chance alone. The adjusted p allows for how many were run (Holm).`),
          asked.length > 0 && folded(`All ${num(asked.length)} tests`, [{ key: "number", label: "Test", num: true }, { key: "table", label: "Table" }, { key: "method", label: "Method" }, { key: "asked", label: "Columns" }, { key: "p", num: true }, { key: "p_holm", label: "p, adjusted", num: true }], asked)))));
  // The style goes in as text: this app's own content policy refuses style elements, even in a page it only writes.
  const style = await fonts() + REPORT_STYLE;
  return `<!doctype html>\n${page.documentElement.outerHTML.replace("</head>", () => `<style>${style}</style></head>`).replace("</body>", () => `<script>${LIVE}</script></body>`)}`;
}
