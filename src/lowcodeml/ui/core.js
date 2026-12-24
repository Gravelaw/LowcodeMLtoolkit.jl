// Building blocks shared by every page: elements, requests, background jobs, tables and dialogs.
// Text always goes in through textContent, so data can never become markup.

export function h(tag, props, ...children) {
  return fill(document.createElement(tag), props, children);
}
export function s(tag, props, ...children) {
  return fill(document.createElementNS("http://www.w3.org/2000/svg", tag), props, children);
}
function fill(node, props, children) {
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value == null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "style") for (const [k, v] of Object.entries(value)) node.style.setProperty(k, v);
    else if (key === "value") node.value = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(9).flatMap((c) => (c instanceof NodeList ? [...c] : c)).filter((c) => c != null && c !== false));
  return node;
}

// ---- requests

const fromAddress = new URLSearchParams(location.hash.slice(1)).get("token");
if (fromAddress) {
  sessionStorage.setItem("token", fromAddress);
  history.replaceState(null, "", location.pathname + "#/");
}

export class ApiError extends Error {
  constructor(body) {
    super(body.title);
    this.code = body.code;
    this.details = body.details ?? [];
  }
}

async function send(method, path, body) {
  const headers = { Authorization: `Bearer ${sessionStorage.getItem("token") ?? ""}` };
  const raw = body instanceof Blob;
  if (body !== undefined && !raw) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(`/api/${path}`, { method, headers, body: raw || body === undefined ? body : JSON.stringify(body) });
  } catch {
    throw new ApiError({ title: "The app is not answering. Check that 'lowcodeml ui' is still running.", code: "offline" });
  }
  if (response.ok) return response;
  let problem = { title: `The request failed (${response.status}).` };
  try {
    problem = { ...problem, ...(await response.json()) };
  } catch {
    // Not every failure has a JSON body; the status line above is enough.
  }
  throw new ApiError(problem);
}
export const get = async (path) => (await send("GET", path)).json();
export const post = async (path, body = {}) => (await send("POST", path, body)).json();
export const put = async (path, body) => (await send("PUT", path, body)).json();
export const del = async (path) => (await send("DELETE", path)).json();
export const blob = async (path) => (await send("GET", path)).blob();
export const url = encodeURIComponent;

// ---- numbers and words

export function num(value, digits = 4) {
  if (value == null || value === "") return "–";
  if (typeof value !== "number") return String(value);
  if (Number.isInteger(value)) return value.toLocaleString("en-US");
  const size = Math.abs(value);
  if (size !== 0 && (size < 1e-4 || size >= 1e9)) return value.toExponential(2);
  if (size >= 1000) return value.toLocaleString("en-US", { maximumFractionDigits: size >= 1e5 ? 0 : 1 });
  return value.toLocaleString("en-US", { maximumSignificantDigits: digits });
}
export const pct = (share, digits = 1) => (share == null ? "–" : `${(100 * share).toFixed(digits)}%`);
export const pText = (p) => (p == null ? "–" : p < 0.0001 ? "< 0.0001" : p.toFixed(4));
export const range = (pair) => (pair ? `${num(pair[0])} to ${num(pair[1])}` : "–");
export const when = (iso) => new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
export const size = (bytes) =>
  bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : bytes >= 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} KB`;
export const plural = (n, word) => `${n.toLocaleString("en-US")} ${word}${n === 1 ? "" : "s"}`;

// ---- small pieces

export const button = (label, onclick, kind = "", more = {}) => h("button", { type: "button", class: kind, onclick, ...more }, label);
export const chip = (label, kind = "") => h("span", { class: `chip ${kind}` }, label);
export const card = (title, ...body) => {
  const tools = Array.isArray(title) ? title.slice(1) : [];
  const name = Array.isArray(title) ? title[0] : title;
  return h("section", { class: "card" }, name && h("header", null, h("h2", null, name), tools), body);
};
export const note = (kind, title, ...body) => h("div", { class: `note ${kind}` }, h("b", null, title), body);
export const facts = (pairs) => h("dl", { class: "facts" }, pairs.filter(Boolean).map(([k, v]) => [h("dt", null, k), h("dd", null, v)]));
export const empty = (title, text, ...actions) =>
  h("div", { class: "card empty" }, h("h2", null, title), h("p", null, text), h("div", { class: "row", style: { "justify-content": "center" } }, actions));

export function field(label, control, hint) {
  return h("label", { class: "field" }, h("span", null, label), control, hint && h("small", null, hint));
}
export function select(options, value, onchange) {
  const node = h("select", { onchange: onchange && (() => onchange(node.value)) });
  for (const o of options) {
    const [key, label] = Array.isArray(o) ? o : [o, o];
    node.append(h("option", { value: key, selected: key === value }, label));
  }
  return node;
}
/** A choice in the page header, where a visible label would only repeat the title. */
export function picker(label, options, value, onchange) {
  const node = select(options, value, onchange);
  node.setAttribute("aria-label", label);
  return h("div", null, node);
}
export const input = (value = "", more = {}) => h("input", { value: String(value ?? ""), ...more });
export function checks(legend, options, chosen, hint) {
  const boxes = options.map((o) => h("input", { type: "checkbox", value: o, checked: chosen.includes(o) }));
  const node = h("fieldset", null, h("legend", null, legend), hint && h("small", null, hint),
    h("div", { class: "choices" }, boxes.map((b, i) => h("label", { class: "check" }, b, options[i]))));
  Object.defineProperty(node, "chosen", { get: () => boxes.filter((b) => b.checked).map((b) => b.value) });
  return node;
}
export function form(label, submit, ...body) {
  const go = h("button", { class: "main" }, label);
  const said = h("div", { role: "alert" });
  const node = h("form", {
    class: "form",
    onsubmit: async (event) => {
      event.preventDefault();
      said.replaceChildren();
      go.disabled = true;
      try {
        await submit();
      } catch (error) {
        said.replaceChildren(problem(error));
      } finally {
        go.disabled = false;
      }
    },
  }, body, said, h("div", null, go));
  return node;
}

export function problem(error) {
  if (!(error instanceof ApiError)) console.error(error);
  const rows = error.details ?? [];
  const keys = [...new Set(rows.flatMap((r) => Object.keys(r)))];
  return note("bad", error.message,
    keys.length > 0 && h("details", null, h("summary", null, `Show ${plural(rows.length, "example")}`),
      table(keys.map((k) => ({ key: k, label: k })), rows)));
}
export function toast(text) {
  const node = h("div", { class: "toast" }, text);
  document.getElementById("toasts").replaceChildren(node);
  setTimeout(() => node.remove(), 4000);
}

export function dialog(title, body, actions = []) {
  const box = h("dialog", { "aria-label": title }, h("h2", null, title), body);
  const close = () => box.close();
  box.append(h("div", { class: "actions" }, actions.map((a) => a(close))));
  box.addEventListener("close", () => box.remove());
  document.body.append(box);
  box.showModal();
  return { box, close };
}
export const closer = (label = "Cancel") => (close) => button(label, close);

// ---- tables

/** columns: [{key, label, num, render, wrap}] */
export function table(columns, rows, { pick, picked, label } = {}) {
  return h("div", { class: "scroll", tabindex: rows.length > 12 ? 0 : null, role: "region", "aria-label": label ?? "Table" },
    h("table", null,
      h("thead", null, h("tr", null, columns.map((c) => h("th", { scope: "col", class: c.num ? "num" : "" }, c.label ?? c.key)))),
      h("tbody", null, rows.map((row, i) =>
        h("tr", { class: `${pick ? "pick" : ""} ${picked?.(row) ? "on" : ""}`, onclick: pick && ((e) => e.target.closest("button,input,select,a") || pick(row)) },
          columns.map((c, n) => {
            const shown = c.render ? c.render(row, i) : cell(row[c.key]);
            const content = pick && n === 0 && typeof shown !== "object" ? h("button", { class: "link", type: "button", onclick: () => pick(row), "aria-pressed": String(!!picked?.(row)) }, shown) : shown;
            return h("td", { class: `${c.num ? "num" : ""} ${c.wrap ? "wrap" : ""}`, title: typeof shown === "string" && shown.length > 30 ? shown : null }, content);
          }))))));
}
const cell = (v) => (v == null ? h("i", null, "missing") : typeof v === "number" ? num(v, 6) : typeof v === "boolean" ? (v ? "yes" : "no") : String(v));
const plain = (v) => (v == null ? "" : String(v));

/** Copies as a real table for Word, Outlook and Excel, and as tab-separated text for everything else. */
export async function copyTable(columns, rows) {
  const names = columns.map((c) => c.label ?? c.key);
  const values = rows.map((r) => columns.map((c) => plain(r[c.key])));
  const text = [names, ...values].map((line) => line.map((v) => v.replace(/[\t\r\n]+/g, " ")).join("\t")).join("\n");
  const markup = h("table", null, h("tr", null, names.map((n) => h("th", null, n))), values.map((r) => h("tr", null, r.map((v) => h("td", null, v)))));
  try {
    await navigator.clipboard.write([new ClipboardItem({
      "text/plain": new Blob([text], { type: "text/plain" }),
      "text/html": new Blob([markup.outerHTML], { type: "text/html" }),
    })]);
    toast("Copied. Paste it into Excel, Word or a mail.");
  } catch {
    toast("The browser refused to copy. Select the table and press Ctrl+C.");
  }
}
export function save(content, name) {
  const link = h("a", { href: URL.createObjectURL(content), download: name });
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

// ---- background jobs

export const FINISHED = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

/** Run a job with visible progress. Resolves with its result, or with undefined when it was cancelled or hidden. */
export async function run(project, kind, params, title) {
  const home = `projects/${url(project)}/jobs`;
  const job = await post(home, { kind, params });
  const stage = h("p", { role: "status" }, "Waiting");
  const bar = h("span");
  const meter = h("div", { class: "progress unknown" }, bar);
  let hidden = false;
  const { box, close } = dialog(title, [stage, meter, h("p", { class: "soft small" }, "It runs in its own process. Cancel really stops it.")], [
    () => button("Keep working", () => { hidden = true; close(); }),
    () => button("Cancel", () => post(`${home}/${job.id}/cancel`)),
  ]);
  box.addEventListener("cancel", () => (hidden = true));
  let state = job;
  while (!FINISHED.has(state.state)) {
    await new Promise((done) => setTimeout(done, 250));
    state = await get(`${home}/${job.id}`);
    stage.textContent = state.stage ?? "";
    meter.classList.toggle("unknown", state.share == null);
    bar.style.width = state.share == null ? "" : `${Math.round(100 * state.share)}%`;
  }
  if (!hidden) close();
  if (state.state === "succeeded") {
    if (!hidden) return state.result;
    toast(`Done: ${title}`);
    return undefined;
  }
  if (state.state === "cancelled") {
    toast(`Cancelled: ${title}`);
    return undefined;
  }
  const error = new ApiError({ title: state.error.message, code: state.error.code, details: state.error.details });
  if (hidden) toast(`Failed: ${title}. ${error.message}`);
  throw error;
}
