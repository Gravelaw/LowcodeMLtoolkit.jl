// Building blocks shared by every page: elements, requests, background jobs, tables and dialogs.
// Text always goes in through textContent, so data can never become markup.
import { icon } from "./icons.js";
import { oneStop, stopIn } from "./keys.js";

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

/** Columns with values that were accepted as blanks, because they did not fit the type of the table before. A new type brings them back. */
export const madeBlank = (info) => Object.entries(info.compared?.misfits ?? {}).map(([c, f]) => [info.renamed[c] ?? c, f]).filter(([c, f]) => (info.types[c] ?? f.type) === f.type).map(([c]) => c);
/** Whether a column called this, such as customer_id, only tells rows apart, unlike an amount such as different_customer_id. `names_rows` in data.py asks the same. */
const WORDS_IN_ID = /(paid|valid|covid|grid|acid|void|solid|liquid|fluid|humid|rapid|hybrid|android|steroid|centroid|thyroid)$|^(aid|bid|did|hid|kid|lid|mid|rid|arid|avid|laid|maid|raid|said|skid|braid|plaid|rigid|vivid|lipid|timid|squid|orchid|pyramid|plasmid|sigmoid|opioid|asteroid|medicaid)$/;
const inSmall = (column) => ((word) => Boolean(word) && !WORDS_IN_ID.test(word))(column.match(/(?:^|[^A-Za-z])([a-z]+id)$/)?.[1]);
export const namesRows = (column) => (/(^|[^A-Za-z])(id|Id|ID)$|[a-z](Id|ID)$|^U?SUBJID$/.test(column) || inSmall(column)) && !/^(number_of|different|average|total|median|spread)_/.test(column);

/** A column with a time of day and the nearest one with a date, which are one moment together, or nothing. `columns`: [{name, type}]. `day_beside` in data.py finds the same. */
export const dayAndClock = (columns) => {
  const at = columns.findIndex((c) => c.type === "time"), far = (c) => Math.abs(columns.indexOf(c) - at), days = columns.filter((c) => isType(c.type, "date"));
  return at < 0 || !days.length ? null : { day: days.reduce((a, b) => (far(b) < far(a) ? b : a)).name, clock: columns[at].name };
};
/** Columns that a fix made as dates. The other new columns do not say what they hold. */
export const madeDates = (info) => info.steps.filter((s) => s.op === "derive" && /^\s*(with_time|read_date|from_unix)\(/.test(s.formula) && info.derived.includes(s.name)).map((s) => s.name);

// ---- requests

/** The key of the address, until the app has answered to it. An old address must not replace the key of the open tabs. */
let offered = new URLSearchParams(location.hash.slice(1)).get("token");
/** The app opens its first page with a word that gives the key once, because other accounts can read that address. */
const word = new URLSearchParams(location.hash.slice(1)).get("start");
if (offered || word) history.replaceState(null, "", location.pathname + "#/");
let entering = word && fetch("/api/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ word }) })
  .then(async (r) => { if (r.ok) offered = (await r.json()).token; }).catch(() => {});

export class ApiError extends Error {
  constructor(body) {
    super(body.title);
    this.code = body.code;
    this.details = body.details ?? [];
  }
}

/** Asks to let a Python file of the project run; set by app.js. Resolves with true when it was allowed. */
export const permission = { ask: async () => false };
/** Do something, and when it needs code that was not allowed yet, ask and do it once more. */
async function asking(project, work) {
  try {
    return await work();
  } catch (error) {
    const file = error instanceof ApiError && error.code === "code" && error.details[0];
    if (!project || !file?.sha256 || !(await permission.ask(project, file))) throw error;
    return work();
  }
}

/** Whether the app answers: null, "silent", "restarted" (it refuses our key) or "no key". `changed` is set by app.js, which tells the person and asks again. */
export const connection = { lost: null, changed: () => {} };
const answers = (lost) => {
  if (connection.lost === lost) return;
  connection.lost = lost;
  connection.changed();
};
const OFFLINE = { title: "The app is not answering. Check that 'ithax-ml ui' is still running.", code: "offline" };
const signedIn = () => ({ Authorization: `Bearer ${offered ?? localStorage.getItem("token") ?? ""}` });
// Another tab was opened with the address of a new start, so this one gets in again too.
addEventListener("storage", (e) => e.key === "token" && connection.lost && get("app").catch(() => {}));
const send = (method, path, body) => asking(path.match(/^projects\/([^/]+)\//)?.slice(1).map(decodeURIComponent)[0], () => sendOnce(method, path, body));
async function sendOnce(method, path, body) {
  if (entering) await entering;
  entering = null;
  const headers = signedIn(), mine = offered, known = mine ?? localStorage.getItem("token");
  const raw = body instanceof Blob;
  if (body !== undefined && !raw) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(`/api/${path}`, { method, headers, body: raw || body === undefined ? body : JSON.stringify(body) });
  } catch {
    answers("silent");
    throw new ApiError(OFFLINE);
  }
  if (mine) {
    const refused = response.status === 401, stored = localStorage.getItem("token");
    if (!refused) localStorage.setItem("token", mine); // for every tab of this address. It is only ever sent as a header, never as a cookie.
    if (offered === mine) offered = null;
    if (refused && stored && stored !== mine) return sendOnce(method, path, body);
  }
  answers(response.status !== 401 ? null : known ? "restarted" : "no key");
  if (response.ok) return response;
  let problem = { title: `The request failed (${response.status}).` };
  try {
    problem = { ...problem, ...(await response.json()) };
  } catch {
    // Not every failure has a JSON body; the status line above is enough.
  }
  throw new ApiError(problem);
}
/** Send a file. Only XMLHttpRequest tells how much has left. Resolves with undefined when it was cancelled. */
function sendFile(path, file, report) {
  return new Promise((done, fail) => {
    const request = new XMLHttpRequest();
    request.open("POST", `/api/${path}`);
    for (const [name, value] of Object.entries(signedIn())) request.setRequestHeader(name, value);
    request.upload.onprogress = (e) => report(e.loaded / Math.max(e.total, 1), () => request.abort());
    request.onabort = () => done(undefined);
    request.onerror = () => fail(new ApiError(OFFLINE));
    request.onload = () => {
      let answer = {};
      try {
        answer = JSON.parse(request.responseText);
      } catch {
        // Not every failure has a JSON body; the status says enough.
      }
      request.status < 300 ? done(answer) : fail(new ApiError({ title: `The request failed (${request.status}).`, ...answer }));
    };
    report(0, () => request.abort());
    request.send(file);
  });
}
export const get = async (path) => (await send("GET", path)).json();
export const post = async (path, body = {}) => (await send("POST", path, body)).json();
export const put = async (path, body) => (await send("PUT", path, body)).json();
export const del = async (path) => (await send("DELETE", path)).json();
/** A file from the app. With `body` the file is made of what is sent. */
export const blob = async (path, body) => (await send(body ? "POST" : "GET", path, body)).blob();
export const url = encodeURIComponent;
const NAME = /^[A-Za-z0-9][A-Za-z0-9 _-]{0,63}$/, RESERVED = /^(con|prn|aux|nul|com\d|lpt\d)$/i;
/** The nearest usable name to the words of a file, a sheet or a folder: `fit_name` in project.py, so that the page names a table as the other ways do. */
export function tableName(words) {
  let name = words.replaceAll(".", "_").trim().slice(0, 64).trim();
  if (!NAME.test(name)) {
    const plain = words.replaceAll("ß", "ss").normalize("NFKD").replace(/\p{M}/gu, ""), ends = /^[_ -]+|[_ -]+$/g;
    name = plain.replace(/[ _-]*(?:[^A-Za-z0-9 _-]+[ _-]*)+/g, "_").replace(ends, "").slice(0, 64).replace(ends, "") || "table";
  }
  return RESERVED.test(name) ? `${name}_table` : name;
}

// ---- what the pages remember while the app is open

const remembered = [];
/** For a Map or Set whose keys begin with the project, as JSON or before a slash: it is emptied when the project is deleted, so that a new one of the same name begins without it. */
export const byProject = (kept) => (remembered.push(kept), kept);
export const forgetProject = (id) => moveProject(id);
/** What was typed goes along to the new name of a project, or is forgotten without one. */
export function moveProject(id, name) {
  const begins = JSON.stringify([id]).slice(0, -1);
  for (const kept of remembered) for (const key of [...kept.keys()]) {
    const plain = key === id || key.startsWith(`${id}/`);
    if (!plain && key !== `${begins}]` && !key.startsWith(`${begins},`)) continue;
    const value = kept instanceof Map && kept.get(key), now = name && (plain ? name + key.slice(id.length) : JSON.stringify([name]).slice(0, -1) + key.slice(begins.length));
    kept.delete(key);
    if (now) kept instanceof Map ? kept.set(now, value) : kept.add(now);
  }
}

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
/** A share in words, such as 8 in 10. */
export const inTen = (share) => (Math.abs(share * 10 - Math.round(share * 10)) < 1e-9 ? `${Math.round(share * 10)} in 10` : `${Math.round(share * 100)} in 100`);
export const pct = (share, digits = 1) => (share == null ? "–" : `${(100 * share).toFixed(digits)}%`);
export const pText = (p) => (p == null ? "–" : p < 0.0001 ? "< 0.0001" : p.toFixed(4));
export const range = (pair) => (pair ? `${num(pair[0])} to ${num(pair[1])}` : "–");
export const when = (iso) => new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
export const size = (bytes) =>
  bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : bytes >= 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} KB`;
/** For a run whose rows were deleted under Disk space. */
export const rowsGone = (run) => run.rows_deleted && notice("warn", "The rows behind this run were deleted to free up disk space. Its scores stay and it can still predict. Explanations from its own rows, the test score, registering and exporting may no longer work.");
let families = {}, kinds = {};
/** The families of the column types, as the server lists them. */
export const learnTypes = (known, named) => ([families, kinds] = [known, named]);
const ZONED = "datetime:"; // and a time zone behind it
/** The time zone of a type, or nothing. */
export const zoneOf = (type) => (type?.startsWith(ZONED) ? type.slice(ZONED.length) : "");
/** Date and time in this zone, or without one. */
export const inZone = (zone) => (zone ? ZONED + zone : "datetime");
/** Every zone that the browser knows, by continent, with the one of this computer first. */
export const zoneGroups = (now) => {
  const all = Intl.supportedValuesOf?.("timeZone") ?? [], first = [...new Set([now, Intl.DateTimeFormat().resolvedOptions().timeZone].filter(Boolean))], groups = new Map();
  for (const zone of all) groups.set(zone.split("/")[0], [...(groups.get(zone.split("/")[0]) ?? []), zone]);
  return [["Nearest", first], ...groups].map(([group, zones]) => ({ group, options: zones.filter((z) => group === "Nearest" || !first.includes(z)).map((z) => [z, z.replaceAll("_", " ")]) }));
};
const plainType = (type) => (zoneOf(type) ? "datetime" : type);
/** Whether a column type belongs to one of these families: whole, decimal, yes or no, date, moment, label, text. */
export const isType = (type, ...wanted) => wanted.includes(families[plainType(type)]);
/** The type of a column in words, with the way it is written when that is not the usual one. */
export const typeWords = (type) => {
  const kind = kinds[plainType(type)];
  if (zoneOf(type)) return `${kind.called.toLowerCase()} in ${zoneOf(type).replaceAll("_", " ")}`;
  return !kind ? type : `${kind.called.toLowerCase()}${kind.base === type ? "" : ` such as ${kind.example}`}`;
};
/** What a type is stored as: `base` without its way of writing, `native` in Polars and `sql` in DuckDB. */
export const kindOfType = (type) => (zoneOf(type) ? { ...kinds.datetime, base: type, native: `Datetime("us", "${zoneOf(type)}")`, sql: "TIMESTAMP WITH TIME ZONE" } : kinds[type]);
const GROUPS = [["Numbers", "whole", "decimal"], ["Yes or no", "yes or no"], ["Time", "date", "moment", "of time"], ["Words", "label", "text"]];
const EXACT = "decimal_2"; // stands for every number of places in the list
/** The type in the list that a type belongs to, without its way of writing and its places. */
export const inList = (type) => (zoneOf(type) ? "datetime" : kinds[type].places == null ? kinds[type].base : EXACT);
/** The types that a person can choose, in groups, each with its name in Polars. */
export const typeGroups = () => {
  const listed = Object.keys(kinds).filter((k) => inList(k) === k);
  const named = (k) => { const { called, native, places } = kinds[k]; return [k, places != null ? "Exact decimal (Decimal)" : called === native ? called : `${called} (${native})`]; };
  const family = (k) => (kinds[k].length || k === "time" ? "of time" : families[k]); // numbers for a chart, but time for whoever chooses
  return [...GROUPS.map(([group, ...wanted]) => ({ group, options: listed.filter((k) => wanted.includes(family(k)) && !kinds[k].size).map(named) })), { group: "Other sizes, for other programs", options: listed.filter((k) => kinds[k].size).map(named) }];
};
/** An exact decimal with another number of places, written in the same way. */
export const withPlaces = (type, places) => type.replace(/\d$/, places);
/** The ways to write a type, as choices, or none when there is only one. */
export const writtenAs = (type) => {
  const ways = Object.keys(kinds).filter((k) => kinds[k].base === kinds[type]?.base);
  return ways.length > 1 ? ways.map((k) => [k, kinds[k].example]) : [];
};
/** A note from the import, with the types called as in the lists. */
export const inWords = (note) => note.replace(/\b(date_dmy|date_mdy|amount_comma)\b/g, (type) => `"${typeWords(type)}"`);
export const plural = (n, word) => `${n.toLocaleString("en-US")} ${word}${n === 1 ? "" : "s"}`;
/** The length of one period of a forecast, in words. */
export const onePeriod = (every) => (every === "number" ? "one step" : /^\d/.test(every) ? every : `one ${every}`);
const LENGTHS = [["week", 604800], ["day", 86400], ["hour", 3600], ["minute", 60], ["second", 1]], IN_YEAR = { month: 12, quarter: 4, year: 1 };
/** What so many periods are in real time: 300 of one second are "300 seconds (5 minutes)". The same as `real_time` in forecasting.py. */
export function realTime(n, every) {
  if (every === "number") return plural(n, "step");
  const [, size, unit] = every.match(/^(\d*) ?(.*?)s?$/), said = plural(n * (size || 1), unit), parts = [];
  if (IN_YEAR[unit]) parts.push([Math.floor(n / IN_YEAR[unit]), "year"], [n % IN_YEAR[unit], unit]);
  else if (unit === "weekday") parts.push([n % 5 ? 0 : n / 5, "week"]);
  else {
    let left = n * (size || 1) * LENGTHS.find(([name]) => name === unit)[1];
    for (const [name, length] of LENGTHS) if (name !== "week" || left % length === 0) { // 10 days stay 10 days, and 14 are 2 weeks
      parts.push([Math.floor(left / length), name]);
      left %= length;
    }
  }
  const longer = parts.filter(([count]) => count).map(([count, name]) => plural(count, name)).join(" ");
  return longer && longer !== said ? `${said} (${longer})` : said;
}

// ---- keeping what somebody was doing

/** Enough to find the same control again after it was drawn anew. */
const describe = (node) => ({ tag: node.tagName, name: node.getAttribute("aria-label") ?? node.closest("label")?.textContent ?? node.textContent });
/** Draw a part of the page anew. Each table stays where it was scrolled to, and `mend` keeps the keyboard on the same control. */
export function steady(root, draw) {
  const places = [...root.querySelectorAll(".scroll")].map((b) => [b.getAttribute("aria-label"), b.scrollTop, b.scrollLeft]);
  draw();
  for (const box of root.querySelectorAll(".scroll")) {
    const place = places.find(([label]) => label === box.getAttribute("aria-label"));
    if (place) [, box.scrollTop, box.scrollLeft] = place;
  }
}
const usable = (node) => node.isConnected && !node.disabled && node.checkVisibility();
/** The control that had the keyboard focus last, and everything around it. Nothing, once somebody left it on purpose. */
let held = null;
document.addEventListener("focusin", ({ target }) => {
  const around = [];
  for (let at = target.parentElement; at; at = at.parentElement) around.push(at);
  held = { node: target, around };
});
document.addEventListener("focusout", ({ target }) => queueMicrotask(() => {
  if (held?.node === target && document.activeElement !== target && usable(target)) held = null;
}));
/**
 * The control with the focus is gone, because its part of the page was drawn again or it did its work. The focus goes
 * to the control that took its place, or else to the heading of that part, so nobody starts again at the top.
 */
function mend() {
  const now = document.activeElement ?? document.body;
  if (!held || usable(held.node) || (now !== document.body && now !== held.node)) return;
  const near = held.around.filter((n) => n.isConnected), { tag, name } = describe(held.node);
  const opened = held.around.find((n) => n.matches("[popover]")); // a choice of a menu that closed: back to its button
  const from = opened && document.querySelector(`[popovertarget="${opened.id}"]`);
  let next = from && usable(from) ? from : near.length && ([...near[0].querySelectorAll(tag)].find((n) => usable(n) && describe(n).name === name) ?? stopIn(near[0]));
  for (const part of near) {
    if (next || part === document.body) break;
    next = [...part.querySelectorAll('h1, h2, h3, h4, [aria-current="step"]')].find(usable);
    if (part.matches("main, dialog")) break;
  }
  next ||= document.querySelector("main h1");
  if (next && !next.matches("a, button, input, select, textarea, [tabindex]")) next.tabIndex = -1;
  next?.focus({ preventScroll: true });
}
new MutationObserver(mend).observe(document.body, { childList: true, subtree: true, attributeFilter: ["hidden", "disabled"] });
/**
 * A button that is at work takes no clicks and keeps the focus, which `disabled` would take away. Returns the function
 * that gives it back.
 */
export function busy(node) {
  node.setAttribute("aria-disabled", "true");
  return () => node.removeAttribute("aria-disabled");
}
document.addEventListener("click", (e) => {
  if (!e.target.closest?.('[aria-disabled="true"]')) return;
  e.preventDefault();
  e.stopImmediatePropagation();
}, true);

/** Say one short sentence to people who listen to the page. Everybody else sees the same in its place. */
export function tell(text) {
  // Behind an open dialog nothing is read out, so each dialog has a line of its own.
  const place = [...document.querySelectorAll("dialog[open]")].at(-1), words = h("p", null, text);
  (place ? place.querySelector(":scope > .spoken") ?? place.appendChild(spoken()) : document.getElementById("spoken")).append(words);
  setTimeout(() => words.remove(), 8000);
}
const spoken = () => h("div", { class: "spoken unseen", role: "status", "aria-atomic": "false" });

/**
 * An answer that belongs to earlier choices says so and fades, until `replaceChildren` puts the new one there.
 * `words` tell what happens next. Without them it is current again.
 */
export function aged(holder, words) {
  const said = holder.querySelector(":scope > .older");
  holder.classList.toggle("stale", Boolean(words) && !holder.querySelector(":scope > .empty") && holder.childElementCount > (said ? 1 : 0));
  if (!holder.classList.contains("stale")) return said?.remove();
  said ? (said.textContent = words) : holder.prepend(h("p", { class: "older", role: "status" }, words));
}
const parts = new Map();
/** A form with what was chosen in it and its answer. Coming back to `key` gives the same one, as it was left. */
export function kept(key, make) {
  const name = JSON.stringify(key), part = parts.get(name) ?? make();
  parts.delete(name);
  parts.set(name, part); // the last one used goes to the end
  if (parts.size > 12) parts.delete(parts.keys().next().value);
  return part;
}
export const forget = (key) => parts.delete(JSON.stringify(key));

// ---- small pieces

/** A button that says so when its action fails, and takes no second click while it is at work. */
export const button = (label, onclick, kind = "", more = {}) => {
  let free;
  const node = h("button", {
    type: "button", class: kind, ...more,
    onclick: async (event) => {
      try {
        const work = onclick(event);
        if (work instanceof Promise) free = busy(node);
        await work;
      } catch (error) {
        if (!(error instanceof ApiError)) console.error(error);
        toast(error.message, true);
      } finally {
        free?.();
      }
    },
  }, label);
  return node;
};
/** What is folded, by page: remembered in this browser. The address without its project and table says which page it is. */
const folds = JSON.parse(localStorage.getItem("folds") ?? "{}");
const place = () => {
  const [path, search] = location.hash.split("?");
  return [path.split("/")[2] ?? "", new URLSearchParams(search).get("view")].filter(Boolean).join(" ");
};
const isFolded = (title) => Boolean(folds[place()]?.includes(title));
function setFolded(title, on) {
  const others = (folds[place()] ?? []).filter((t) => t !== title);
  folds[place()] = on ? [...others, title].slice(-40) : others;
  localStorage.setItem("folds", JSON.stringify(folds));
}
/**
 * What can be held to make something larger or smaller: by dragging, with the arrow keys, and back to the usual size with
 * a double click or Enter. `upright` is an edge between left and right. `turned` is for a pane that lies on the other side of it.
 * `say` is called when the size changes in another way. now(), least() and most() are in pixels, `set` takes the wanted size, or null for the usual one.
 */
function holdable(kind, label, { upright, turned = false, folds = false, now, least, most, set, says = (size) => `${size} pixels` }) {
  const [less, larger] = upright ? ["ArrowLeft", "ArrowRight"] : ["ArrowUp", "ArrowDown"], way = turned ? -1 : 1;
  const place = (e) => way * (upright ? e.clientX : e.clientY);
  const say = () => {
    for (const [name, value] of [["valuemin", folds ? 0 : least()], ["valuemax", most()], ["valuenow", now()], ["valuetext", says(now())]]) node.setAttribute(`aria-${name}`, value);
  };
  const to = (wanted) => {
    set(wanted);
    say();
  };
  let from = null; // where the drag began, and how large it was
  const end = () => {
    from = null;
    delete document.documentElement.dataset.sizing;
  };
  const node = h("div", { class: `edge ${kind}`, role: "separator", tabindex: 0, "aria-orientation": upright ? "vertical" : "horizontal", "aria-label": label, title: `Drag to change the ${upright ? "width" : "height"}. Double-click or press Enter for the usual ${upright ? "width" : "height"}.`,
    onfocus: say,
    onpointerdown: (e) => {
      if (e.button) return;
      e.preventDefault(); // no text gets selected on the way
      e.stopPropagation();
      node.setPointerCapture(e.pointerId);
      from = { at: place(e), size: now() };
      document.documentElement.dataset.sizing = upright ? "width" : "height";
    },
    onpointermove: (e) => from && place(e) !== from.at && to(from.size + place(e) - from.at),
    onpointerup: end, onpointercancel: end, onlostpointercapture: end,
    ondblclick: () => to(null),
    onkeydown: (e) => {
      if (e.key === "Enter") return to(null);
      const size = now(), step = { [less]: -16 * way, [larger]: 16 * way }[e.key];
      const wanted = step ? (step < 0 && size <= least() ? 0 : step > 0 && !size ? least() : size + step) : { Home: least(), End: most() }[e.key];
      if (wanted == null || e.ctrlKey || e.metaKey || e.altKey) return;
      e.preventDefault();
      e.stopPropagation();
      to(wanted);
    } });
  // Read out with its value also by those who only pass by it.
  new ResizeObserver(() => node.isConnected && say()).observe(node);
  return Object.assign(node, { say });
}
/**
 * The edge of a pane, which makes it wider or narrower. The width is remembered in this browser and stands in --menu-width
 * or --panel-width, which `theme.js` sets before the first paint. `pane` finds the pane, `most` says how wide it may get.
 * `shut` and `fold` are for a pane that also folds when it is made very narrow.
 */
export function edge(label, key, { pane, least, usual, most, shut = () => false, fold, turned }) {
  return holdable(`${key}-edge`, label, { upright: true, turned, folds: Boolean(fold), least: () => least, most,
    now: () => (shut() ? 0 : Math.round(pane().getBoundingClientRect().width)), says: (size) => (size ? `${size} pixels` : "Folded"),
    set: (wanted) => {
      const size = wanted ?? usual, folds = Boolean(fold) && size < least * 0.6;
      if (folds !== shut()) fold?.();
      if (folds) return;
      const next = Math.round(Math.max(least, Math.min(most(), size)));
      document.documentElement.style.setProperty(`--${key}-width`, `${next}px`);
      localStorage.setItem(`${key}-width`, next);
    } });
}
/** How high the reader made a diagram, chart or table, by page and name: remembered in this browser. */
const tall = JSON.parse(localStorage.getItem("heights") ?? "{}");
export const heightOf = (name) => tall[place()]?.[name];
function keepHeight(name, size) {
  const { [name]: _, ...others } = tall[place()] ?? {};
  tall[place()] = Object.fromEntries(Object.entries(size == null ? others : { ...others, [name]: size }).slice(-40));
  localStorage.setItem("heights", JSON.stringify(tall));
}
const LOW = 160; // a heading and three lines
/** Nothing gets higher than twice the window. */
export const highest = () => 2 * innerHeight;
/** The lower edge of a diagram, chart or table. `set` gets the height, or null for the usual one. */
export function lowerEdge(label, { name, now, least = () => LOW, most, set }) {
  return holdable("lower-edge", `Height of ${label}`, { least, now, most, set: (wanted) => {
    const size = wanted == null ? null : Math.round(Math.max(least(), Math.min(most(), wanted)));
    keepHeight(name(), size);
    set(size);
  } });
}
const OPENS = 320; // what is lower than this has nothing to gain from an edge or the full screen
/**
 * Give a box that scrolls a lower edge. It lies on the last pixels of the box, so it is always at its end. A `free` box can
 * also be made higher than what is in it, as a sheet to work on.
 */
export function sizable(box, label, name = () => label, free = false) {
  const show = (size) => (size ? box.style.setProperty("--pane-height", `${size}px`) : box.style.removeProperty("--pane-height"));
  const node = lowerEdge(label, { name, now: () => box.offsetHeight, most: () => Math.max(LOW, Math.min(highest(), free ? Infinity : box.scrollHeight + box.offsetHeight - box.clientHeight)), set: show });
  let first = true;
  box.append(node);
  new ResizeObserver(() => {
    if (!box.isConnected) return;
    if (first) show(heightOf(name()));
    first = false;
    node.say();
    const high = free || box.scrollHeight > OPENS;
    node.hidden = !high && !heightOf(name());
    box.classList.toggle("large", high || box.scrollWidth > box.clientWidth + 24);
  }).observe(box);
  return box;
}
/**
 * The button that opens a part of a page on the full screen. The styles show it only where the part has a large table
 * or diagram; a chart has its own. A part that is drawn again on the way needs a parent with `data-whole`.
 */
export const fullScreen = () => button(document.fullscreenElement ? "Leave full screen" : "Full screen", (e) => (document.fullscreenElement ? document.exitFullscreen() : (e.currentTarget.closest("[data-whole]") ?? e.currentTarget.closest("section")).requestFullscreen()), "text whole");
document.addEventListener("fullscreenchange", () => {
  for (const node of document.querySelectorAll(".whole")) node.textContent = document.fullscreenElement ? "Leave full screen" : "Full screen";
  if (!document.fullscreenElement && !messages.closest("dialog[open]")) document.body.append(messages);
});
const PANEL = "*panel"; // the whole left panel, next to the titles of the parts
/**
 * The small button that folds a part and opens it again. The styles read its state and hide what belongs to it, so a
 * part that is drawn again needs nothing else. It only shows on parts of a page, not in dialogs.
 */
function folder(title, key = title) {
  const say = () => {
    const shut = isFolded(key);
    node.setAttribute("aria-expanded", String(!shut));
    node.setAttribute("aria-label", `${shut ? "Open" : "Fold"} ${title}`);
    node.title = shut ? "Open" : "Fold";
  };
  const node = h("button", { type: "button", class: "folder", onclick: () => {
    setFolded(key, !isFolded(key));
    say();
    tellFolds();
  } });
  say();
  tellFolds();
  return node;
}
/** Open what was folded at the right, because a new answer was asked for. */
function openAnswers() {
  for (const node of document.querySelectorAll('.says .folder[aria-expanded="false"]')) node.click();
  if (folds[place()]) folds[place()] = folds[place()].filter((t) => t === PANEL || STEPS.has(t));
  localStorage.setItem("folds", JSON.stringify(folds));
}
const STEPS = new Set();
/** The whole line of a heading folds its part. What stands on it, such as a button, keeps its own click. */
const foldsAt = (e) => {
  if (!e.target.closest("button, a, input, select, label") && !String(getSelection())) e.currentTarget.querySelector(":scope > .folder")?.click();
};
/**
 * A part of the page: heading, tools on the right, content. `title` can be { title, key, brief }: `key` for a heading that
 * changes, so that the part stays folded, and `brief` for a few words on what is inside, for when it is folded. Without
 * `brief`, these are the text right below the heading, if there is one.
 */
export function section(given, tools, ...body) {
  const { title, key, brief } = given?.title ? given : { title: given };
  if (typeof title !== "string") return h("section", null, h("header", null, h("h2", null, title), h("div", { class: "tools" }, tools, fullScreen())), body);
  const words = h("small", { class: "chosen" }, brief), arrow = folder(title, key);
  const node = h("section", null, h("header", { onclick: foldsAt }, arrow, h("h2", null, title), words, h("div", { class: "tools" }, tools, fullScreen())), body);
  const say = () => (words.textContent = isOpen(arrow) ? "" : node.querySelector(":scope > header + p:not([hidden])")?.textContent ?? "");
  if (!brief) {
    say();
    arrow.addEventListener("click", say);
  }
  return node;
}
/** Folds all parts that stand below the links of a page, or opens them when all are folded. */
function foldAll() {
  const node = button("Fold all", () => {
    const all = foldsOf(node), open = all.filter(isOpen);
    for (const one of open.length ? open : all) one.click();
  }, "text fold-all");
  tellFolds();
  return node;
}
const isOpen = (arrow) => arrow.getAttribute("aria-expanded") === "true";
const foldsOf = (node) => [...node.closest(".jumps").parentElement.querySelectorAll("section > header > .folder")].filter((n) => n.checkVisibility());
let telling = false;
/** The words of "Fold all" follow the parts, also when those are drawn later or folded one by one. */
function tellFolds() {
  if (telling) return;
  telling = true;
  requestAnimationFrame(() => {
    telling = false;
    for (const node of document.querySelectorAll(".fold-all")) {
      const all = foldsOf(node);
      node.hidden = all.length < 2;
      node.textContent = all.some(isOpen) ? "Fold all" : "Open all";
    }
  });
}
/** Something is wrong or needs care. There is no "good" notice: success is the result itself. */
export const notice = (kind, text, ...more) => h("div", { class: `notice ${kind}` }, h("p", null, text), more);
/** The items by what `key` says of them, as a Map. */
export function grouped(items, key) {
  const out = new Map();
  for (const item of items) out.set(key(item), [...(out.get(key(item)) ?? []), item]);
  return out;
}
export const list = (items) => h("ul", null, items.map((i) => h("li", null, i)));
export const facts = (pairs) => h("dl", { class: "facts" }, pairs.filter(Boolean).map(([k, v]) => [h("dt", null, k), h("dd", null, v)]));
export const fold = (title, ...body) => h("details", null, h("summary", null, title), h("div", { class: "folded" }, body));
/** The heading of one of several steps that follow each other. `chosen`: a few words about it for when it is folded. */
export function step(number, title, chosen) {
  STEPS.add(title);
  return h("div", { class: "step", onclick: foldsAt }, folder(title), h("h2", null, h("span", { class: "number" }, String(number)), " ", title), chosen && h("small", { class: "chosen" }, chosen));
}
/** A page or a part that has nothing to show yet: what it is for, and how to begin. */
export const empty = (title, ...body) => h("section", { class: "empty" }, h("h2", null, title), body);
/**
 * One choice out of a few, as cards with a line of explanation. options: [value, label, hint].
 * `value` of the result is the chosen one.
 */
export function picks(legend, name, options, value, onchange) {
  const node = h("fieldset", { class: "picks" }, h("legend", null, legend), options.map(([key, label, hint]) =>
    h("label", { class: "pick" }, h("input", { type: "radio", name, value: key, checked: key === value, onchange: () => onchange?.(key) }), h("b", null, label), hint && [" ", h("small", null, hint)])));
  return { node, get value() { return node.querySelector("input:checked").value; } };
}
/**
 * One choice out of many, for the panel at the left: only the chosen one shows, and a click opens all of them with
 * their explanations. options, onchange and the result are those of `picks`.
 */
export function choice(legend, options, value, onchange) {
  const id = `choice-${(choices += 1)}`, words = h("b"), opener = h("button", { type: "button", class: "choice", popovertarget: id }, words);
  const items = options.map(([key, label, hint]) => h("button", { type: "button", class: "option-card", onclick: () => {
    menu.hidePopover();
    opener.focus({ preventScroll: true });
    if (key === value) return;
    value = key;
    say();
    onchange?.(key);
  } }, h("b", null, label), hint && [" ", h("small", null, hint)]));
  const menu = h("div", { id, popover: "auto", class: "options", role: "group", "aria-label": legend }, items);
  const chosen = () => options.findIndex(([key]) => key === value);
  const say = () => {
    words.textContent = options[chosen()][1];
    opener.setAttribute("aria-label", `${legend}: ${words.textContent}`);
    items.forEach((item, i) => (i === chosen() ? item.setAttribute("aria-current", "true") : item.removeAttribute("aria-current")));
  };
  /** Below the button, or higher where the screen ends. */
  const place = () => {
    const at = opener.getBoundingClientRect(), high = Math.min(Math.max(innerHeight - at.bottom - 18, 300), innerHeight - 24);
    menu.style.left = `${Math.max(12, Math.min(at.left, innerWidth - 12 - Math.min(660, innerWidth - 24)))}px`;
    menu.style.top = `${Math.max(12, Math.min(at.bottom + 6, innerHeight - 12 - high))}px`;
    menu.style.maxHeight = `${high}px`;
  };
  menu.addEventListener("beforetoggle", (e) => {
    if (e.newState === "open") place();
    (e.newState === "open" ? addEventListener : removeEventListener)("scroll", place, true);
    (e.newState === "open" ? addEventListener : removeEventListener)("resize", place);
  });
  menu.addEventListener("toggle", (e) => e.newState === "open" && items[chosen()].focus());
  menu.addEventListener("keydown", (e) => {
    const across = getComputedStyle(menu).gridTemplateColumns.split(" ").length, now = items.indexOf(document.activeElement);
    const to = { ArrowRight: now + 1, ArrowLeft: now - 1, ArrowDown: now + across, ArrowUp: now - across, Home: 0, End: items.length - 1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    items[to]?.focus();
  });
  say();
  return { node: h("div", { class: "field" }, h("div", { class: "of-many" }, h("span", null, legend), h("small", null, `${options.length} to choose from`)), opener, menu), get value() { return value; }, set value(key) {
    value = key;
    say();
    onchange?.(key);
  } };
}
let choices = 0;
/**
 * The actions of a part that are seldom needed, behind one button "More". A head shows three buttons at most, and the
 * others stand in here. Use buttons and links as for `section`.
 */
export const more = (...items) => menuOf("More", items);
/** The same with another word on the button, and `opts` for its attributes. */
export function menuOf(words, items, opts = {}) {
  const id = `choice-${(choices += 1)}`, opener = h("button", { type: "button", popovertarget: id, ...opts }, h("span", { class: "word" }, words), h("span", { class: "arrow", "aria-hidden": "true" }));
  const menu = h("div", { id, popover: "auto", class: "menu of-actions" }, items);
  const place = () => beneath(menu, opener);
  menu.addEventListener("toggle", (e) => {
    if (e.newState === "open") place();
    (e.newState === "open" ? addEventListener : removeEventListener)("scroll", place, true);
    (e.newState === "open" ? addEventListener : removeEventListener)("resize", place);
  });
  menu.addEventListener("click", () => menu.hidePopover());
  return [opener, menu];
}
/** Put an open menu below the button that opened it, or above it where the screen ends. */
export function beneath(menu, opener) {
  const at = opener.getBoundingClientRect(), top = at.bottom + 4 + menu.offsetHeight > innerHeight ? at.top - menu.offsetHeight - 4 : at.bottom + 4;
  Object.assign(menu.style, { left: `${Math.max(8, Math.min(at.left, innerWidth - menu.offsetWidth - 8))}px`, top: `${Math.max(8, top)}px`, right: "auto", bottom: "auto" });
}
/** A model as a choice: [key, short name, why to take it]. What the engine writes in brackets goes to the second line. */
export const modelPick = ([key, { label }], hints) => {
  const [name, more] = label.split(/ \((.*)\)$/);
  return [key, name, [more && `${more[0].toUpperCase()}${more.slice(1)}.`, hints[key]].filter(Boolean).join(" ")];
};
/**
 * Left: what you decide. Right: what the data says. The panel stays in sight while the answer moves, and scrolls by
 * itself when it is longer than the screen. Its button, or a part with the class "stay", stays at the lower edge of
 * what can be seen of it. The button in its heading folds the panel, which gives its room to the answer.
 */
export function split(left, right) {
  const turn = (words, kind, name, ...more) => h("button", { type: "button", class: kind, title: words, "aria-label": words, "aria-expanded": String(kind === "pane-fold"), onclick: () => {
    setFolded(PANEL, kind === "pane-fold");
    say();
    (kind === "pane-fold" ? open : shut).focus({ preventScroll: true });
  } }, icon(name), more);
  const shut = turn("Fold the settings", "pane-fold", "menu"), open = turn("Open the settings", "pane-open", "unfold", h("span", null, "Settings"));
  const panel = h("aside", { class: "panel" }, h("div", { class: "pane-head" }, "Settings", shut), left);
  heights.observe(panel);
  const size = edge("Width of the settings", "panel", { pane: () => panel, least: 260, usual: 300, most: () => Math.min(600, Math.round(panel.parentElement.clientWidth / 2)) });
  const node = h("div", { class: "split" }, panel, open, size, h("div", { class: "says" }, right)), say = () => node.classList.toggle("shut", isFolded(PANEL));
  say();
  return node;
}
/** For a link that fills in the panel: it must not lead to a folded one. */
export const openPanel = () => setFolded(PANEL, false);
/**
 * Whether the page has room for two parts beside each other, `wide` pixels of it: the same as `@container page` in style.css.
 * The menu takes room, too, so the width of the window does not tell. `changed` is called when the answer changes, as long
 * as `node` is on the page.
 */
export function room(wide = 700, node, changed) {
  const main = document.getElementById("main"), look = () => {
    const { paddingLeft, paddingRight } = getComputedStyle(main);
    return main.clientWidth - parseFloat(paddingLeft) - parseFloat(paddingRight) >= wide;
  };
  let now = look();
  if (changed) {
    let seen = false;
    const watch = new ResizeObserver(() => {
      seen ||= node.isConnected;
      if (seen && !node.isConnected) return watch.disconnect();
      if (now !== (now = look())) changed(now);
    });
    watch.observe(main);
  }
  return { get matches() { return look(); } };
}
/**
 * Tell the styles how much of the panel lies below the edge of the screen, and how high the bar with its button is: what
 * gets the keyboard focus must not lie behind it.
 */
const reach = () => {
  const beside = innerHeight >= 480 && room().matches, sticks = (n) => n.offsetHeight > 0 && getComputedStyle(n).position === "sticky";
  let over = 0; // what covers the answer: a panel that stands below it, at the lower edge
  for (const panel of document.querySelectorAll(".split > .panel")) {
    const bars = [...panel.querySelectorAll(":scope > .stay, form > .go")];
    for (const n of bars) if (!seen.has(n)) seen.add(n) && heights.observe(n);
    panel.style.setProperty("--below", `${beside ? Math.max(0, Math.round(panel.getBoundingClientRect().bottom - innerHeight)) : 0}px`);
    panel.style.setProperty("--bar", `${Math.max(0, ...bars.filter(sticks).map((n) => n.offsetHeight))}px`);
    if (!beside && sticks(panel)) over = panel.offsetHeight;
  }
  document.documentElement.style.setProperty("--bar", `${over}px`);
};
const seen = new WeakSet(), heights = new ResizeObserver(reach);
addEventListener("scroll", reach, { passive: true });
addEventListener("resize", reach);

/** Links to the parts of a long answer. pairs: [words, element or nothing]. */
export function jumps(pairs) {
  return h("nav", { class: "jumps", "aria-label": "Parts of this answer" }, pairs.filter(([, part]) => part).map(([words, part]) => button(words, () => goTo(part), "text")), foldAll());
}
/**
 * Choices, and what comes of them: the outcome stays in sight beside the choices where there is room. Below that, the page
 * is one column: the first choice, what was found out, the other choices, and the last part of the outcome.
 */
export const withOutcome = (choices, outcome) => h("div", { class: "beside-each" }, h("div", null, choices), h("div", { class: "outcome" }, outcome));
/** Bring a part of the page into sight, and open it when it was folded. */
export function goTo(part) {
  part.querySelector('.folder[aria-expanded="false"]')?.click();
  part.tabIndex = -1;
  part.focus({ preventScroll: true });
  part.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
}

export function field(label, control, hint) {
  const words = h("span", null, label), more = hint && h("small", null, hint);
  if (more && control.matches("input, select, textarea")) { // the hint is read after the name, not as a part of it
    [words.id, more.id] = [newId(), newId()];
    control.setAttribute("aria-labelledby", words.id);
    describedBy(control, more);
  }
  return h("label", { class: "field" }, words, control, more);
}
let ids = 0;
const newId = () => `words-${(ids += 1)}`;
/** `words` are read after the name of `control`. With `on` false they no longer are. */
export function describedBy(control, words, on = true) {
  words.id ||= newId();
  const all = new Set((control.getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean));
  on ? all.add(words.id) : all.delete(words.id);
  all.size ? control.setAttribute("aria-describedby", [...all].join(" ")) : control.removeAttribute("aria-describedby");
}
/** When `work` fails, it is because of what stands in `control`. The form marks that field and goes to it. */
export async function blame(control, work) {
  try {
    return await work;
  } catch (error) {
    throw error.code === "offline" ? error : Object.assign(error, { control });
  }
}
export const tick = (label, box) => h("label", { class: "check" }, box, h("span", null, label));
export const checkbox = (checked = false, more = {}) => h("input", { type: "checkbox", checked, ...more });
export function select(options, value, onchange, more = {}) {
  const node = h("select", { ...more, onchange: onchange && (() => onchange(node.value)) });
  const add = (to, o) => {
    if (o.options) return to.append(o.options.reduce((part, one) => (add(part, one), part), h("optgroup", { label: o.group })));
    const [key, label] = Array.isArray(o) ? o : [o, o];
    to.append(h("option", { value: key, selected: key === value }, label));
  };
  for (const o of options) add(node, o);
  if (options.length > MANY) searchable(node);
  return node;
}
/**
 * One column or more, in their order: a list for the first, and once that is chosen a list for the next one below it.
 * options: names. start: the names chosen at first. More:
 *   none: the first line of the first list, when nothing is chosen; then: the label of every list after the first;
 *   words: how the first list calls a column; hint: a line below the first list.
 * Returns {node, chosen}. `node` sends "change", as every field does.
 */
export function chain(label, options, start = [], { none = "Choose a column", then = "And", words = (c) => c, hint } = {}) {
  let chosen = start.filter((c) => options.includes(c));
  const node = h("div", { class: "form" });
  const draw = (focus) => {
    const open = chosen.length < options.length ? chosen.length + 1 : chosen.length;
    const lists = Array.from({ length: open }, (_, i) => select([["", i ? "Nothing else" : none], ...options.filter((c) => c === chosen[i] || !chosen.includes(c)).map((c) => [c, i ? c : words(c)])], chosen[i] ?? "", (c) => {
      const had = lists[i] === document.activeElement;
      chosen = chosen.flatMap((old, at) => (at !== i ? [old] : c ? [c] : []));
      if (c && i === chosen.length) chosen.push(c);
      draw(had ? i : null);
    }));
    node.replaceChildren(...lists.map((list, i) => field(i ? then : label, list, i ? null : hint)));
    if (focus != null) lists[focus]?.focus({ preventScroll: true });
  };
  draw();
  return { node, get chosen() { return [...chosen]; } };
}
const MANY = 30;
/** A list with hundreds of columns opens as a list with a search. Everything else about it stays a normal select. */
function searchable(node) {
  const open = () => {
    const found = h("ul", { class: "files" }), all = [...node.options];
    const take = (o) => {
      close();
      node.focus();
      if (o.value === node.value) return;
      node.value = o.value;
      for (const kind of ["input", "change"]) node.dispatchEvent(new Event(kind, { bubbles: true }));
    };
    const refresh = () => {
      const wanted = box.value.trim().toLowerCase(), hits = all.filter((o) => o.text.toLowerCase().includes(wanted));
      if (wanted) hits.sort((a, b) => b.text.toLowerCase().endsWith(wanted) - a.text.toLowerCase().endsWith(wanted)); // x_2 before x_20
      found.replaceChildren(...(hits.length ? hits.map((o) => h("li", null, button(o.text, () => take(o), "", { "aria-current": o.selected ? "true" : null }))) : [h("li", null, "Nothing matches.")]));
    };
    const box = input("", { type: "search", "aria-label": "Search in this list", placeholder: `Search in ${all.length}`, oninput: refresh, onkeydown: (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        found.querySelector("button")?.click();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        found.querySelector("button")?.focus();
      }
    } });
    found.addEventListener("keydown", (e) => {
      const to = e.key === "ArrowDown" ? "nextElementSibling" : e.key === "ArrowUp" ? "previousElementSibling" : null;
      if (!to) return;
      e.preventDefault();
      (e.target.closest("li")[to]?.querySelector("button") ?? (to === "previousElementSibling" ? box : e.target)).focus();
    });
    const { close } = dialog(node.closest("label")?.querySelector("span")?.textContent || node.getAttribute("aria-label") || "Choose one", [box, found], [closer("Cancel")]);
    refresh();
    found.querySelector("[aria-current]")?.scrollIntoView({ block: "center" });
    box.focus();
  };
  node.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    node.focus();
    open();
  });
  node.addEventListener("keydown", (e) => {
    if (!["Enter", " ", "F4"].includes(e.key) && !(e.altKey && e.key === "ArrowDown")) return; // letters and arrows work as in every list
    e.preventDefault();
    open();
  });
}
export const input = (value = "", more = {}) => h("input", { value: String(value ?? ""), ...more });
/** options: values, or [value, label] pairs. */
export function checks(legend, options, chosen, hint) {
  const pairs = options.map((o) => (Array.isArray(o) ? o : [o, o]));
  const boxes = pairs.map(([o]) => checkbox(chosen.includes(o), { value: o }));
  const all = (on) => {
    for (const b of boxes) b.checked = on && !b.closest("label").hidden;
  };
  const node = h("fieldset", null, h("legend", null, legend), hint && h("small", null, hint),
    options.length > 8 && h("div", { class: "tools" }, button("All", () => all(true), "text"), button("None", () => all(false), "text")),
    h("div", { class: "choices" }, boxes.map((b, i) => tick(pairs[i][1], b))));
  Object.defineProperty(node, "chosen", { get: () => boxes.filter((b) => b.checked).map((b) => b.value) });
  return node;
}
/**
 * Shows that work is going on. say(text, cancel, share) updates it, and an empty text hides it. Without a share
 * (0 to 1) the bar only moves, because nobody knows how long that step takes. `enough` ends a tuning with the best so far.
 */
export function progress() {
  let stop, finish;
  const words = h("span", { role: "status" }), part = h("span", { class: "part" }), bar = h("progress", { max: 1, "aria-label": "Progress" });
  // One button for the whole time: a new one at every update would lose clicks and the keyboard focus.
  const cancelling = button("Cancel", () => stop(), "text");
  const finishing = button("Finish now, keep the best", () => finish(), "text");
  const node = h("div", { class: "stage", hidden: true }, words, bar, part, finishing, cancelling);
  const say = (text, cancel, share, enough) => {
    stop = cancel;
    finish = enough;
    finishing.hidden = !enough;
    node.hidden = !text;
    cancelling.hidden = !cancel;
    if (words.textContent !== text) words.textContent = words.title = text; // the title for where the line is cut
    part.textContent = share == null ? "" : pct(share, 0);
    share == null ? bar.removeAttribute("value") : (bar.value = share);
  };
  return { node, say };
}
/** `submit(say)` may call say(text, cancel, share) to report on a job while the form waits. */
export function form(label, submit, ...body) {
  const go = h("button", { class: "main" }, label);
  const said = h("div", { role: "alert" });
  const { node: stage, say } = progress();
  return h("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      if (go.ariaDisabled === "true") return;
      said.replaceChildren();
      if (go.closest(".split > .panel")) openAnswers();
      const free = busy(go);
      try {
        await submit(say);
      } catch (error) {
        said.replaceChildren(problem(error));
        said.scrollIntoView({ block: "nearest" });
        if (error.control) wrong(error.control, said);
      } finally {
        free();
        say("");
      }
    },
  }, body, h("div", { class: "row go" }, go, stage), said);
}

/**
 * What to do with values that do not fit the types of the table before, asked per column. `error` is the refusal, with
 * examples. `read` gives the settings that the same import or query needs to go through.
 */
export function fitting(error) {
  const columns = [...grouped(error.details, (d) => d.column).entries()], OWN = "Use the type of the new rows";
  const choices = columns.map(([, [{ own }]]) => select([["own", `${OWN} (${typeWords(own)})`], ["blank", "Make them blank"]], "own"));
  const all = select([["", "Choose for each column"], ["own", OWN], ["blank", "Make them blank"]], "", () => all.value && choices.forEach((one) => { one.value = all.value; }));
  const some = (rows) => [...new Set(rows.map((r) => `"${r.value.trim().slice(0, 40)}"`))].slice(0, 3).join(", ");
  return {
    node: h("fieldset", { class: "form" }, h("legend", null, "Values that do not fit"), columns.length > 3 && field("All columns", all),
      columns.map(([column, rows], i) => field(`${column}: ${plural(rows[0].count, "value")}`, choices[i], `Expected: ${typeWords(rows[0].type)}. Found, for example: ${some(rows)}.`))),
    read: () => ({ own_types: columns.flatMap(([c], i) => (choices[i].value === "own" ? [c] : [])), accept_blanks: columns.flatMap(([c], i) => (choices[i].value === "blank" ? [c] : [])) }),
  };
}

/** Mark the field that `said` is about, until something else is typed there. */
export function wrong(control, said) {
  control.setAttribute("aria-invalid", "true");
  describedBy(control, said);
  control.focus();
  control.addEventListener("input", () => {
    control.removeAttribute("aria-invalid");
    describedBy(control, said, false);
  }, { once: true });
}

export function problem(error) {
  if (!(error instanceof ApiError)) console.error(error);
  const rows = error.details ?? [];
  const keys = [...new Set(rows.flatMap((r) => Object.keys(r)))];
  return notice("bad", error.message, rows.length > 1 && fold(`Show ${plural(rows.length, "example")}`, table(keys.map((key) => ({ key })), rows)));
}
/**
 * A short message in the corner. One with a link stays longer, and a problem stays until it is closed. `link` is an
 * address, or {words, act} for something that can be done about it.
 */
export function toast(text, bad = false, link = null) {
  const node = h("div", { class: `toast ${bad ? "bad" : ""}` }, h("span", null, text, link && [" ", link.act ? button(link.words, () => { node.remove(); return link.act(); }, "text") : h("a", { href: link }, "Open")]),
    (bad || link) && h("button", { type: "button", class: "text", "aria-label": "Close this message", onclick: () => node.remove() }, "×"));
  // What lies behind an open dialog is dimmed and cannot be clicked.
  const place = [...document.querySelectorAll("dialog[open]")].at(-1) ?? document.fullscreenElement ?? document.body;
  if (messages.parentElement !== place) place.append(messages);
  messages.replaceChildren(node);
  if (!bad) setTimeout(() => node.remove(), link ? 10000 : 4000);
}
const messages = document.getElementById("toasts"); // held here, because a dialog that draws itself anew takes it out of the page

/**
 * `box.mayClose(words)` is asked before Escape, Close or a step back closes it: it says `words` once when something would be lost.
 * It opens on the first field of a short form, else on its title, so that it is read from the beginning.
 */
export function dialog(title, body, actions = [closer()]) {
  const opener = held, name = h("h2", { tabindex: -1 }, title), box = h("dialog", { "aria-label": title }, name, spoken(), body);
  const close = () => box.close();
  const row = box.querySelector("form > .go"); // Cancel belongs beside the button that sends the form
  if (row) {
    row.append(...actions.map((a) => a(close, box)));
    row.classList.add("onward"); // in sight below a long form, with the progress
  } else if (actions.length) box.append(h("div", { class: "actions" }, actions.map((a) => a(close, box))));
  // Escape and Close are easily pressed by mistake, so they ask once more when something was filled in. "Cancel" says it.
  const filled = new Set();
  let warned = false;
  box.addEventListener("input", (e) => {
    if (e.target.type !== "search") filled.add(e.target);
    warned = false;
  });
  box.mayClose = (words, counts = (n) => n.isConnected) => {
    if (warned || ![...filled].some(counts)) return true;
    warned = true;
    toast(words);
    return false;
  };
  box.addEventListener("cancel", (e) => e.target === box && !box.mayClose("Press Escape again to close this without what you filled in.") && e.preventDefault());
  box.addEventListener("close", () => {
    if (box.contains(messages)) document.body.append(messages);
    box.remove();
    if (document.activeElement !== document.body) return;
    held = opener; // the button that opened it may have been drawn again since
    mend();
  });
  document.body.append(box);
  box.showModal();
  const fields = [...box.querySelectorAll("form :is(input, select, textarea)")], [first] = fields;
  const short = first && usable(first) && fields.filter(usable).length <= 6 && !first.matches("[type=checkbox], [type=radio], [type=file], [type=search]");
  (short ? first : name).focus({ preventScroll: true });
  return { box, close };
}
export const closer = (label = "Close") => (close, box) => button(label, () => (label !== "Close" || box.mayClose("What you filled in here is not saved. Press Close again to leave without it.", (n) => n.isConnected && n.closest("form"))) && close()); // outside a form a list only changes what is shown
export const copyText = (text) => navigator.clipboard.writeText(text).then(() => toast("Copied."));

// ---- tables

/** A value as the table holds it. Beyond 15 digits there is only the rounding of the computer, as in 0.30000000000000004. */
export const asStored = (value) => (typeof value === "number" ? String(Number(value.toPrecision(15))) : String(value));

const YEARS = /(^|[^A-Za-z])(year|yr)$|[a-z]Year$/i;
/** One precision for a whole column, so digits line up. A year or a number that names something has no comma. */
export function precision(values, name) {
  const numbers = values.filter((v) => typeof v === "number");
  if ((namesRows(name) || YEARS.test(name)) && !name.includes(" ") && numbers.every(Number.isInteger)) return String;
  if (numbers.every(Number.isInteger)) return (v) => num(v, 6);
  let largest = 0;
  for (const v of numbers) largest = Math.max(largest, Math.abs(v));
  // As many decimals as the values have, if they are few: 34.73 beside 1,529.17 is money. An average has endless ones.
  let long = 0;
  for (const v of numbers) long = Math.max(long, asStored(v).split(/[.e]/)[1]?.length ?? 0);
  const digits = Math.min(6, Math.max(long <= 4 ? long : 2, 3 - Math.floor(Math.log10(largest || 1))));
  return (v) => (typeof v !== "number" || (v !== 0 && Math.abs(v) < 0.5 * 10 ** -digits) || largest >= 1e9 ? num(Math.abs(v) >= 1e9 && Math.abs(v) < 1e15 ? Math.round(v) : v) // not 2.06e+9 beside 2,140,549,626
    : v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }));
}
const cell = (v) => (v == null ? h("i", null, "blank") : typeof v === "boolean" ? (v ? "yes" : "no") : String(v));

/** The edge has a shadow where a table goes on to the right. A few hidden pixels hide nothing that must be read. */
const beyond = (box) => {
  box.classList.toggle("beyond", box.scrollWidth - box.clientWidth - box.scrollLeft > 24);
  box.style.setProperty("--bar", `${box.offsetWidth - box.clientWidth}px`); // the shadow belongs beside the scrollbar, not under it
};
/** A table that does not fit can be reached with the Tab key, so that the arrow keys can move it. In a list the focus moves it up and down. */
const sizes = new ResizeObserver((seen) => {
  for (const { target: box } of seen) {
    box.classList.remove("narrow");
    if (box.scrollWidth <= box.clientWidth) continue;
    box.style.setProperty("--stays", `${Math.floor(0.4 * box.clientWidth)}px`);
    box.classList.add("narrow");
  }
  for (const { target: box } of seen) beyond(box);
  for (const { target: box } of seen) box.scrollWidth > box.clientWidth || (box.scrollHeight > box.clientHeight && !box.querySelector("[role=grid]")) ? (box.tabIndex = 0) : box.removeAttribute("tabindex");
});
/**
 * columns: [{key, label, num, render, wrap, sort, head}]; sort: a key or a function of the row; head: this column names
 * the row, so it is read out with every other cell. Give each table a `label`, its name. `order` remembers
 * {key, down} for a table that is drawn again. With `sorting`, the rows are a part of a larger table that somebody
 * else sorts: every heading calls it with its key, except those with sort: false. Of a table longer than `few`, the first
 * rows are drawn, with a button for all of them: thousands of rows slow down a chart beside them. The result has again(row), which draws one line anew, and
 * listed(), the rows in the order they have now. Where a row or a heading has something to use, the table is one stop of
 * the Tab key, with the arrow keys inside; `each` says what its rows are, such as "columns".
 */
export function table(columns, rows, { picked, label, more, order = {}, sorting, few = Infinity, each = "rows" } = {}) {
  const shown = columns.filter(Boolean).map((c) => ({ ...c, words: precision(c.num ? rows.map((r) => r[c.key]) : [], String(c.label ?? c.key)) }));
  const body = h("tbody"), lines = new Map();
  let listed = rows;
  const made = (row) => {
    const line = h("tr", { class: picked?.(row) ? "on" : "" }, shown.map((c) => {
      const value = c.render ? c.render(row) : typeof row[c.key] === "number" ? c.words(row[c.key]) : cell(row[c.key]);
      return h(c.head ? "th" : "td", { scope: c.head ? "row" : null, class: `${c.num ? "num" : ""} ${c.wrap ? "wrap" : ""}`, title: typeof value === "string" && value.length > (c === shown[0] ? 10 : 30) ? value : null }, value);
    }));
    const extra = more?.(row);
    const all = extra ? [line, h("tr", { class: "more" }, h("td", { colspan: shown.length }, extra))] : [line];
    lines.set(row, all);
    return all;
  };
  let wanted = null;
  const sift = () => {
    for (const [row, all] of lines) for (const line of all) line.hidden = Boolean(wanted) && !wanted(row);
  };
  const draw = (list) => {
    listed = list;
    const rest = list.length > few && h("tr", { class: "more" }, h("td", { colspan: shown.length }, h("small", null, `The first ${num(few)} of ${num(list.length)} rows. `), button("Show all", () => {
      few = Infinity;
      draw(listed);
      box.focus();
    }, "text")));
    body.replaceChildren(...list.slice(0, few).flatMap(made), ...(rest ? [rest] : []));
    sift();
  };
  let first = rows;
  const heads = shown.map((c) => {
    if (sorting && c.sort !== false) {
      return h("th", { scope: "col", class: c.num ? "num" : "", "aria-sort": order.key !== c.key ? "none" : order.down ? "descending" : "ascending" }, button(heading(c), () => sorting(c.key)));
    }
    if (!c.sort) return h("th", { scope: "col", class: c.num ? "num" : "" }, c.label === "" ? h("span", { class: "unseen" }, c.key === "tick" ? "Select" : "Row") : heading(c));
    const of = typeof c.sort === "function" ? c.sort : (r) => r[c.key];
    const sorted = (down) => {
      head.setAttribute("aria-sort", down ? "descending" : "ascending");
      const value = (r) => of(r) ?? null;
      return [...rows].sort((a, b) => {
        const [x, y] = [value(a), value(b)];
        if (x === null || y === null) return (x === null) - (y === null);
        return (down ? -1 : 1) * (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y)));
      });
    };
    const head = h("th", { scope: "col", class: c.num ? "num" : "" }, button(heading(c), () => {
      const down = head.getAttribute("aria-sort") === "ascending";
      for (const other of heads) other.removeAttribute("aria-sort");
      Object.assign(order, { key: c.key, down });
      draw(sorted(down));
    }));
    if (order.key === c.key) first = sorted(order.down);
    return head;
  });
  draw(first);
  const top = h("tr", null, heads), whole = h("table", null, h("thead", null, top), body), naming = (line) => line.querySelector("th") ?? line.cells[0];
  const keys = oneStop(whole, { lines: () => [...body.children].filter((line) => !line.matches(".more")), head: () => top, grid: whole, label, each, name: (line) => (naming(line).querySelector("button, a") ?? naming(line)).textContent });
  const box = h("div", { class: `scroll ${shown[0]?.key === "tick" ? "ticked" : ""}`, role: "region", "aria-label": label ?? "Table" }, whole, keys);
  sizes.observe(box);
  sizable(box, label ?? "the table", () => label ?? box.closest("section")?.querySelector("h2")?.textContent ?? "");
  box.addEventListener("scroll", () => beyond(box), { passive: true });
  /** Show only the rows for which `test` holds. */
  const only = (test) => {
    wanted = test;
    sift();
  };
  return Object.assign(box, { listed: () => listed, only, again: (row) => {
    const [line, ...extra] = lines.get(row) ?? [];
    if (!line) return;
    for (const old of extra) old.remove();
    line.replaceWith(...made(row));
    sift();
  } });
}
const plain = (v) => (v == null ? "" : String(v));

/** What stands above a column, with the unit where it is known. Like `heading` in units.py. */
const heading = (c) => {
  if (c.label instanceof Node) return c.label;
  const name = String(c.label ?? c.key), unit = c.unit?.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  if (!unit || new RegExp(`(?:^|[^\\p{L}\\p{N}])${unit}[^\\p{L}\\p{N}]*$`, "iu").test(name)) return name;
  return name.endsWith(")") ? `${name}, ${c.unit}` : `${name} (${c.unit})`;
};

/** Copies as a real table for Word, Outlook and Excel, and as tab-separated text for everything else. */
export async function copyTable(columns, rows) {
  const names = columns.map(heading).map((name) => name.textContent ?? name);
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

/** Jobs that a page starts by itself. */
export const QUIET = new Set(["profile", "suggest_cleaning", "related_rows", "overview", "about", "look"]);
const FINISHED = new Set(["succeeded", "failed", "cancelled", "interrupted"]);
/** Whether a job tries several settings, so that it can end early with the best so far. */
const triesMany = ({ kind, params }) => kind === "train" && Boolean(params?.search || params?.grid || params?.continue_from || params?.model === "auto");
/** Jobs that are still going, by id. The top bar draws them; `changed` and `words`, the name of a kind of job, are set by app.js. */
export const jobs = { going: new Map(), changed: () => {}, again: () => null, words: (kind) => kind };
/** One job runs at a time. The title of the one that `job` waits for, which may have been started in another tab. */
async function ahead(project, job) {
  const before = Date.parse(job.created), here = [...jobs.going.values()].find((j) => j.queued < before);
  if (here) return here.title;
  const there = (await get(`projects/${url(project)}/jobs`)).findLast((j) => !FINISHED.has(j.state) && Date.parse(j.created) < before);
  return there && jobs.words(there.kind);
}

/**
 * Follow a job to its end. Resolves with {result}, or with {} when it was cancelled.
 * The page stays usable: progress goes to `say` and to the top bar.
 */
export async function follow(project, job, title, say = () => {}) {
  const home = `projects/${url(project)}/jobs/${job.id}`;
  const cancel = () => post(`${home}/cancel`);
  let ending = false;
  const enough = !triesMany(job) ? null : async () => {
    await post(`${home}/finish`);
    ending = true;
    toast("Ending after the models that are being trained now. The best one is kept.");
  };
  const entry = { title, stage: "Waiting", share: null, cancel, enough, kind: job.kind, params: job.params, quiet: QUIET.has(job.kind), running: false, since: Date.now(), project, queued: Date.parse(job.created) };
  jobs.going.set(job.id, entry);
  let state = job, missed = 0;
  try {
    while (!FINISHED.has(state.state)) {
      const first = state.state === "queued" && await ahead(project, job).catch(() => null);
      const words = first ? `Waits for: ${first}` : state.stage ?? "Waiting";
      Object.assign(entry, { stage: words, share: state.share, running: state.state === "running" });
      entry.enough = ending || state.state !== "running" ? null : enough;
      say(words, cancel, state.share, entry.enough);
      jobs.changed();
      await new Promise((done) => setTimeout(done, 300));
      try {
        state = await get(home);
        missed = 0;
      } catch (error) {
        if (error.code === "unauthorized") throw error;
        // A busy computer may miss a few answers, and the job itself goes on. Without the app there is nothing to do but wait.
        if (error.code === "offline") state = { ...state, stage: "Waiting for the app to answer" };
        else if (++missed > 20) throw error;
      }
    }
  } finally {
    jobs.going.delete(job.id);
    jobs.changed();
  }
  if (state.state === "succeeded") return { result: state.result };
  if (state.state === "cancelled") {
    if (state.kept) toast(`Cancelled: ${title}. ${state.kept.said}`, false, jobs.again(project, state));
    return {};
  }
  throw new ApiError({ title: [state.error?.message ?? "The job stopped before it was done.", state.kept?.said].filter(Boolean).join(" "), code: state.error?.code, details: state.error?.details });
}
/** Copy a file into the project and show how far it is. Resolves with undefined when it was cancelled. `beside`: the
 * upload whose types this file holds. */
export async function upload(project, file, say, beside = null) {
  const id = crypto.randomUUID(), entry = { title: `Upload ${file.name}`, stage: "", share: 0, project };
  jobs.going.set(id, entry); // the top bar shows it too, for when the dialog is closed
  try {
    return await sendFile(`projects/${url(project)}/uploads?name=${url(file.name)}${beside ? `&beside=${url(beside)}` : ""}`, file, (share, cancel) => {
      // Everything has left, but the app is still writing it down.
      const stage = share < 1 ? `Uploading ${file.name} (${size(file.size)})` : `Saving ${file.name}`;
      Object.assign(entry, { stage: size(file.size), share, cancel });
      say(stage, cancel, share < 1 ? share : null);
      jobs.changed();
    });
  } finally {
    jobs.going.delete(id);
    jobs.changed();
  }
}
export async function start(project, kind, params, title, say) { // the job keeps its title, for when the page is loaded again
  // Measuring and looking for problems only fill in what can be read, so they make way for work the person asked for.
  if (!QUIET.has(kind)) for (const j of jobs.going.values()) if (j.quiet && j.kind !== "overview") j.cancel().catch(() => {});
  return asking(project, async () => follow(project, await post(`projects/${url(project)}/jobs`, { kind, params, title }), title, say));
}
