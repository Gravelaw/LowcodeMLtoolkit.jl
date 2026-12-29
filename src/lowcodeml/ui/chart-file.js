// Charts as files: an image to paste or save, the numbers as CSV, and the drawings inside a saved report.
import { blob, copyTable, h, s, save, toast } from "./core.js";
import { ink } from "./chart-plot.js";
import { dress } from "./chart-view.js";

const LOOK = ["fill", "stroke", "stroke-width", "stroke-dasharray", "fill-opacity", "font-size", "font-weight", "text-anchor", "paint-order"];
const USUAL = { stroke: "none", "stroke-width": "1px", "stroke-dasharray": "none", "fill-opacity": "1", "text-anchor": "start", "font-weight": "400", "paint-order": "normal" };
const FONT = "system-ui, 'Segoe UI', Roboto, sans-serif";

/**
 * A self-contained copy of a chart in light colours, as it is shown now: zoom, colours, kept values and legend.
 * `wide` draws it at another width. With `tips` the values that a pointer would show go along, for the report.
 */
export function picture(svg, legend, { wide, tips = false } = {}) {
  const { plot } = svg, view = { ...plot.view, wide: wide ?? plot.view.wide ?? 640, tall: undefined }, text = view.text ?? 1;
  const copy = s("svg", { class: "plot" }), stage = h("div", { "data-theme": "light", class: "plot-copy", style: { position: "absolute", left: "-9999px", width: `${view.wide}px` } }, copy);
  dress(stage, view);
  document.body.append(stage);
  const made = plot.draw(view, copy), height = Math.ceil(made.height);
  const names = legend && !legend.hidden ? [...legend.querySelectorAll("[data-series]")].filter((n) => !view.hidden?.has(n.dataset.series)) : [], head = [];
  let y = 0;
  if (view.title) head.push(s("text", { class: "title", x: 4, y: (y += 20 * text) }, view.title));
  if (names.length) {
    let x = 4;
    y += 20 * text;
    for (const name of names) {
      const words = name.lastChild.textContent, sign = name.querySelector(".sign"), lead = sign ? 28 : 14, width = (lead + 12 + words.length * 6.8) * text;
      if (x > 4 && x + width > view.wide) [x, y] = [4, y + 18 * text];
      head.push(sign ? s("g", null, s("g", { transform: `translate(${x},${y - 4 * text - 6})` }, [...sign.childNodes].map((node) => node.cloneNode(true)))) : s("circle", { cx: x + 5, cy: y - 4 * text, r: 4.5, style: { fill: ink(name.dataset.series) } }), s("text", { class: "value", x: x + lead, y }, words));
      x += width;
    }
  }
  if (y) y += 10;
  copy.append(...head.map((node) => (node.setAttribute("transform", `translate(0,${-y})`), node)));
  for (const node of copy.querySelectorAll("*")) {
    if (["clipPath", "g"].includes(node.tagName) || node.parentNode.tagName === "clipPath") continue;
    const look = getComputedStyle(node), letters = node.tagName === "text";
    for (const key of LOOK) {
      const value = look.getPropertyValue(key);
      if (value !== USUAL[key] && (letters || !/^(font|text)/.test(key))) node.setAttribute(key, value);
    }
  }
  for (const node of copy.querySelectorAll("*")) for (const extra of ["class", "style"]) node.removeAttribute(extra);
  if (tips) {
    // Unseen shapes on top, each with its words. Any browser shows them on hover, also where scripts are off.
    copy.append(s("g", { fill: "#000", "fill-opacity": 0 }, made.targets.filter((t, _, all) => !t.near || all.length < 400).slice(0, 3000).map((t) => t.path ? s("path", { d: t.path, "fill-rule": "evenodd" }, s("title", null, t.tip)) : s(t.box ? "rect" : "circle", t.box
      ? { x: t.box[0], y: t.box[1], width: Math.max(0, t.box[2]), height: Math.max(0, t.box[3]) } : { cx: t.x, cy: t.y, r: 9 }, s("title", null, t.tip)))));
    if (made.pick === "x") upright(copy.lastChild, made);
  }
  copy.removeAttribute("class");
  copy.setAttribute("font-family", FONT);
  const size = (from, wider) => {
    copy.setAttribute("viewBox", `${from} ${-y} ${wider} ${height + y}`);
    copy.setAttribute("width", wider);
    copy.setAttribute("height", height + y);
  };
  size(0, view.wide);
  // The margins are guessed from the number of letters. Wide letters, such as capitals, need more, or they are cut off.
  const [left, right] = reach(copy, view.wide);
  size(left, right - left);
  copy.prepend(s("rect", { x: left, y: -y, width: right - left, height: height + y, fill: "#ffffff" }));
  stage.remove();
  // Long fractions only make the file larger.
  return new XMLSerializer().serializeToString(copy).replace(/<[^>]+>/g, (tag) => tag.replace(/(\d\.\d{3})\d+/g, "$1"));
}
/** How far the words go to the left and the right. What a zoomed chart cuts off on purpose does not count. */
function reach(copy, wide) {
  const box = copy.getBoundingClientRect(), scale = box.width / wide || 1, words = [...copy.querySelectorAll("text")].filter((t) => !t.closest("[clip-path]")).map((t) => t.getBoundingClientRect()).filter((b) => b.width);
  const left = Math.min(0, ...words.map((b) => (b.left - box.left) / scale)), right = Math.max(wide, ...words.map((b) => (b.right - box.left) / scale));
  return [left < 0 ? Math.floor(left) - 4 : 0, right > wide ? Math.ceil(right) + 4 : wide];
}
/** On a chart of time the pointer only needs the right period, so each period gets the whole height. */
function upright(layer, { targets, box }) {
  layer.replaceChildren(...targets.map((t, i) => {
    const from = i ? (targets[i - 1].x + t.x) / 2 : box[0], to = i < targets.length - 1 ? (t.x + targets[i + 1].x) / 2 : box[2];
    return s("rect", { x: from, y: box[1], width: Math.max(1, to - from), height: box[3] - box[1] }, s("title", null, t.tip));
  }));
}

export async function pixels(markup) {
  const source = URL.createObjectURL(new Blob([markup], { type: "image/svg+xml" })), image = new Image();
  image.src = source;
  await image.decode();
  const canvas = h("canvas", { width: image.width * 2, height: image.height * 2 });
  canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
  URL.revokeObjectURL(source);
  return new Promise((done) => canvas.toBlob(done));
}
export async function png(markup, name) {
  save(await pixels(markup), name);
  toast("Image saved to your downloads.");
}
/** Copies the picture. Where the browser does not allow that, the numbers. */
export async function copyPicture(markup, data) {
  try {
    await navigator.clipboard.write([new ClipboardItem({ "image/png": pixels(markup) })]);
    toast("Picture copied. For the numbers, switch to Table and copy there.");
  } catch {
    await copyTable(data.columns, data.rows);
  }
}
/** The numbers as an Excel file, made by the app. The last sheet says where they come from: `about` holds pairs of words. */
export async function excel(title, { columns, rows }, name, about = []) {
  const kept = columns.filter(Boolean).map((c) => ({ key: c.key, label: typeof c.label === "string" ? c.label : c.key }));
  const plain = rows.map((r) => Object.fromEntries(kept.map(({ key }) => [key, r[key] ?? null])));
  save(await blob("numbers.xlsx", { title, columns: kept, rows: plain, about: about.filter(([, says]) => says) }), `${name}.xlsx`);
  toast("Numbers saved to your downloads.");
}
/** Text that a spreadsheet would run as a formula gets an apostrophe in front. */
export function csv({ columns, rows }) {
  const cell = (v) => {
    const text = v == null ? "" : typeof v === "string" && /^[=+\-@\t\r]/.test(v) && Number.isNaN(Number(v)) ? `'${v}` : String(v);
    return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
  };
  return "\ufeff" + [columns.map((c) => cell(c.label ?? c.key)), ...rows.map((r) => columns.map((c) => cell(r[c.key])))].map((line) => line.join(",")).join("\r\n") + "\r\n";
}

const DRAWN = new Set(["svg", "g", "rect", "circle", "path", "text", "title", "clipPath"]);
/** A kept picture as a drawing in the page. Only shapes and their looks come through, never scripts or links. */
export function drawn(markup, about) {
  const root = new DOMParser().parseFromString(markup, "image/svg+xml").documentElement;
  if (root.tagName !== "svg") return null;
  const copy = (node) => {
    if (node.nodeType === Node.TEXT_NODE) return node.data;
    if (node.nodeType !== Node.ELEMENT_NODE || !DRAWN.has(node.tagName)) return null;
    const kept = [...node.attributes].filter((a) => /^(id|clip-path|d|x|y|cx|cy|r|rx|width|height|viewBox|transform|fill|stroke|fill-opacity|stroke-width|stroke-dasharray|stroke-linejoin|fill-rule|paint-order|text-anchor|font-size|font-weight|font-family)$/.test(a.name) && !/url\((?!["']?#)/i.test(a.value));
    return s(node.tagName, Object.fromEntries(kept.map((a) => [a.name, a.value])), [...node.childNodes].map(copy));
  };
  const svg = copy(root);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", about);
  svg.setAttribute("class", "kept");
  return svg;
}

/**
 * Makes a kept drawing readable with a pointer: values, zoom and move. It goes into saved reports as text, so it must
 * not use anything from outside itself.
 */
export function enliven(svg) {
  if (!svg.getAttribute("viewBox")) return; // a damaged drawing is shown as it is
  const doc = svg.ownerDocument, whole = svg.getAttribute("viewBox").split(" ").map(Number), tip = doc.createElement("div");
  let part = [...whole], drag = null;
  tip.className = "kept-tip";
  tip.hidden = true;
  svg.style.touchAction = "pan-x pan-y";
  for (const words of svg.querySelectorAll("title")) {
    words.parentNode.words = words.textContent; // the browser's own note would show the same twice
    words.remove();
  }
  const at = (e) => {
    const box = svg.getBoundingClientRect();
    return [part[0] + ((e.clientX - box.left) / box.width) * part[2], part[1] + ((e.clientY - box.top) / box.height) * part[3]];
  };
  const show = (next) => {
    const w = Math.min(whole[2], Math.max(whole[2] / 40, next[2])), high = (w / whole[2]) * whole[3];
    part = [Math.max(whole[0], Math.min(whole[0] + whole[2] - w, next[0])), Math.max(whole[1], Math.min(whole[1] + whole[3] - high, next[1])), w, high];
    svg.setAttribute("viewBox", part.join(" "));
  };
  const zoom = (factor, [x, y]) => show([x - (x - part[0]) * factor, y - (y - part[1]) * factor, part[2] * factor]);
  svg.addEventListener("pointermove", (e) => {
    if (drag) {
      const [x, y] = at(e);
      return show([part[0] + drag[0] - x, part[1] + drag[1] - y, part[2]]);
    }
    const words = e.target.words;
    tip.hidden = !words;
    if (!words) return;
    if (!tip.isConnected) svg.after(tip); // beside the drawing, so that both go together
    tip.textContent = words;
    tip.style.left = `${Math.max(4, Math.min(e.clientX + 14, doc.documentElement.clientWidth - tip.offsetWidth - 4))}px`;
    tip.style.top = `${e.clientY + tip.offsetHeight + 20 > doc.documentElement.clientHeight ? e.clientY - tip.offsetHeight - 10 : e.clientY + 16}px`;
  });
  svg.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "touch" || part[2] === whole[2]) return;
    drag = at(e);
    svg.setPointerCapture(e.pointerId);
  });
  for (const kind of ["pointerup", "pointercancel"]) svg.addEventListener(kind, () => (drag = null));
  svg.addEventListener("pointerleave", () => (tip.hidden = true));
  svg.addEventListener("dblclick", (e) => (part[2] < whole[2] ? show(whole) : zoom(0.5, at(e))));
  svg.addEventListener("wheel", (e) => {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    zoom(Math.exp(Math.max(-60, Math.min(60, e.deltaY)) * 0.004), at(e));
  }, { passive: false });
}
