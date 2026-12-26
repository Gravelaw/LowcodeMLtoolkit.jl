// A network as blocks and arrows, from the columns at the top to the answer at the bottom. Everything that the mouse
// does also works with the keyboard. This file draws and listens; what a change means is decided in pages-network.js.
import { button, h, num, s } from "./core.js";

const WIDTH = 184, HEIGHT = 54, ROW = 104, GAP = 34, EDGE = 48; // of a block, from row to row, between neighbours, around everything
export const STEP_DOWN = ROW;

const BEND = { relu: "ReLU", gelu: "GELU", silu: "SiLU", selu: "SELU", leaky_relu: "Leaky ReLU", elu: "ELU", mish: "Mish", softplus: "Softplus", prelu: "PReLU", softmax: "Softmax", tanh: "tanh", sigmoid: "Sigmoid", none: "straight" };
export const bendName = (key) => BEND[key] ?? key;
const HOW = { beside: "side by side", add: "added up", multiply: "multiplied", take_away: "the first less the others", likeness: "how alike they are", average: "their average", largest: "the largest", last: "the last one", all: "all of them" };
const OF = { all: "all columns", numbers: "numbers", labels: "labels" };

/** What a person calls a block. `name_of` in portable_network.py says the same. */
export function nameOf(node, graph, parts) {
  if (node.label) return node.label;
  const own = node.kind === "custom" && graph.blocks?.[node.block];
  if (own) return own.name;
  const number = node.id.split("_").at(-1);
  return `${parts[node.kind].label}${/^\d+$/.test(number) ? ` ${number}` : ""}`;
}
/** How many of the settings that are folded away are not as usual. */
const rarely = (node, parts) => Object.entries(parts[node.kind].settings).filter(([k, rule]) => rule.more && (node.settings?.[k] ?? rule.standard) !== rule.standard).length;
const LOSS = { squared: "squared error", huber: "Huber loss", absolute: "absolute error", percentage: "error in percent", quantile: "quantile loss", poisson: "Poisson loss", tweedie: "Tweedie loss", cross_entropy: "cross-entropy", focal: "focal loss", range: "range loss" };
/** What a network learns to get right, inside a sentence. */
export const lossName = (loss) => LOSS[loss] ?? loss;
const markOf = () => h("span", { class: "net-mark", "aria-hidden": "true" }, "!");
/** The settings of a block in a few words. */
export function brief(node, graph, parts) {
  const rare = rarely(node, parts);
  return `${main(node, graph, parts)}${rare ? `, ${rare} changed` : ""}`;
}
function main(node, graph, parts) {
  const all = Object.fromEntries(Object.entries(parts[node.kind].settings).map(([k, rule]) => [k, node.settings?.[k] ?? rule.standard]));
  const columns = Array.isArray(all.columns) ? (all.columns.length === 1 ? all.columns[0] : `${all.columns.length} columns`) : OF[all.columns];
  const wide = { input: "as wide", block: "as wide as the block" }[all.like];
  const units = wide ? `${wide}${all.times === 1 ? "" : `, times ${num(all.times)}`}` : all.units === 0 ? "same size" : `${num(all.units)} units`;
  return {
    input: () => columns, embedding: () => columns, tokens: () => `${columns}, ${all.size} each`,
    readings: () => (all.columns !== "all" ? columns : { all: "the oldest first", past: "the past, the oldest first", ahead: "the periods ahead" }[all.part]), per_step: () => `${num(all.size)} for each period`, cut: () => `${num(all.length)} lines in each`, neighbours: () => `${num(all.window)} at a time`, recurrent: () => `${all.memory.toUpperCase()}, ${num(all.units)} units${all.layers > 1 ? `, ${all.layers} layers` : ""}`, window: () => `${all.window} at a time, ${num(all.units)} units`,
    dense: () => `${units}, ${bendName(all.activation)}`, attention: () => `${all.heads} heads`, activation: () => bendName(all.kind),
    normalize: () => ({ batch: "over the rows", layer: "within a row", rms: "by the size of a row" })[all.over], dropout: () => `ignores ${num(100 * all.rate)}%${all.hides === "lines" ? " of the lines" : ""}`, factor: () => "one factor each", join: () => HOW[all.how], pool: () => HOW[all.how],
    output: () => {
      const loss = lossName(all.loss === "auto" ? parts.output.settings.loss.usual ?? "the usual loss" : all.loss);
      return all.members > 1 ? `${all.members} members, ${loss}` : `learns by ${loss}`;
    },
    custom: () => [all.repeat > 1 ? `${all.repeat} times in a row` : `${(graph.blocks?.[node.block]?.nodes.length ?? 2) - 2} blocks inside`, Object.keys(node.set ?? {}).length && "changed"].filter(Boolean).join(", "),
  }[node.kind]?.() ?? "";
}

export const before = (graph, id) => graph.edges.filter(([, b]) => b === id).map(([a]) => a);
export const after = (graph, id) => graph.edges.filter(([a]) => a === id).map(([, b]) => b);
/** The blocks from the columns to the answer, as somebody would read them aloud. */
export function inOrder(graph) {
  const spots = places(graph);
  return graph.nodes.toSorted((a, b) => spots.get(a.id).y - spots.get(b.id).y || spots.get(a.id).x - spots.get(b.id).x);
}
/** Everything that is reached from a block along the arrows. */
export function downstream(graph, id) {
  const seen = new Set(), todo = [id];
  while (todo.length) for (const next of after(graph, todo.pop())) if (!seen.has(next)) {
    seen.add(next);
    todo.push(next);
  }
  return seen;
}

// ---- where the blocks stand

/** A place for every block: rows from top to bottom, and in a row near the blocks they are linked to. */
export function arrange(graph) {
  const ids = graph.nodes.map((n) => n.id), rows = new Map(), going = new Set();
  const depth = (id) => {
    if (rows.has(id)) return rows.get(id);
    if (going.has(id)) return 0; // a circle, which is told as a problem
    going.add(id);
    const row = Math.max(-1, ...before(graph, id).map(depth)) + 1;
    going.delete(id);
    rows.set(id, row);
    return row;
  };
  ids.forEach(depth);
  // A beginning stands right above the first block that reads it.
  for (const id of ids) if (!before(graph, id).length && after(graph, id).length) rows.set(id, Math.max(0, Math.min(...after(graph, id).map((b) => rows.get(b))) - 1));
  const lanes = [];
  for (const id of ids) (lanes[rows.get(id)] ??= []).push(id);
  const x = new Map(ids.map((id) => [id, 0])), middle = (all) => (all.length ? all.reduce((sum, id) => sum + x.get(id), 0) / all.length : null);
  /** Put a lane in the order of where its blocks would like to be, with room between them. */
  const settle = (lane, near) => {
    const wish = new Map(lane.map((id) => [id, middle(near(id)) ?? x.get(id)]));
    lane.sort((a, b) => wish.get(a) - wish.get(b));
    const spots = [];
    lane.forEach((id, i) => spots.push(i ? Math.max(wish.get(id), spots[i - 1] + WIDTH + GAP) : wish.get(id)));
    const shift = lane.reduce((sum, id, i) => sum + wish.get(id) - spots[i], 0) / lane.length;
    lane.forEach((id, i) => x.set(id, spots[i] + shift));
  };
  const filled = lanes.filter(Boolean);
  for (let turn = 0; turn < 4; turn += 1) {
    for (const lane of filled) settle(lane, (id) => before(graph, id));
    for (const lane of filled.toReversed()) settle(lane, (id) => after(graph, id));
  }
  return new Map(ids.map((id) => [id, { x: Math.round(x.get(id)), y: rows.get(id) * ROW }]));
}
/** Where the blocks are: as the user left them, or arranged. Once one was moved, all have a place of their own. */
export function places(graph) {
  if (!graph.nodes.some((n) => n.x != null)) return arrange(graph);
  const spots = new Map(graph.nodes.filter((n) => n.x != null).map((n) => [n.id, { x: n.x, y: n.y }]));
  for (const { id } of graph.nodes) {
    if (spots.has(id)) continue;
    const near = before(graph, id).map((a) => spots.get(a)).filter(Boolean);
    const spot = near.length ? { x: near[0].x, y: Math.max(...near.map((p) => p.y)) + ROW } : { x: Math.max(...[...spots.values()].map((p) => p.x)) + WIDTH + GAP, y: Math.min(...[...spots.values()].map((p) => p.y)) };
    while ([...spots.values()].some((p) => Math.abs(p.x - spot.x) < WIDTH && Math.abs(p.y - spot.y) < HEIGHT)) spot.x += WIDTH + GAP;
    spots.set(id, spot);
  }
  return spots;
}

/** The way of an arrow from the bottom of one block to the top of another, around the blocks that stand between. */
function way(from, to, others) {
  const x1 = from.x + WIDTH / 2, y1 = from.y + HEIGHT, x2 = to.x + WIDTH / 2, y2 = to.y - 5;
  if (y2 > y1) {
    const onLine = (y) => x1 + ((x2 - x1) * (y - y1)) / (y2 - y1);
    const hit = others.filter((o) => o.y + HEIGHT > y1 + 4 && o.y < y2 - 4 && [o.y, o.y + HEIGHT].some((y) => onLine(y) > o.x - 8 && onLine(y) < o.x + WIDTH + 8));
    if (!hit.length) {
      const bend = Math.min(60, (y2 - y1) / 2);
      return { d: `M${x1},${y1}C${x1},${y1 + bend} ${x2},${y2 - bend} ${x2},${y2}`, x: (x1 + x2) / 2, y: (y1 + y2) / 2 };
    }
    // Past the blocks in the way, and past those that this way would meet in turn.
    const past = (side, next) => {
      for (;;) {
        const met = others.filter((o) => o.y + HEIGHT > y1 && o.y < y2 && o.x - 10 < side && o.x + WIDTH + 10 > side);
        if (!met.length) return side;
        side = next(met);
      }
    };
    const beyond = (all) => Math.max(...all.map((o) => o.x + WIDTH)) + 18, ahead = (all) => Math.min(...all.map((o) => o.x)) - 18;
    const right = past(beyond(hit), beyond), left = past(ahead(hit), ahead);
    const side = Math.abs(right - x1) + Math.abs(right - x2) <= Math.abs(left - x1) + Math.abs(left - x2) ? right : left;
    const top = Math.min(y1 + 44, (y1 + y2) / 2), low = Math.max(y2 - 44, (y1 + y2) / 2);
    return { d: `M${x1},${y1}C${x1},${y1 + 26} ${side},${y1 + 14} ${side},${top}L${side},${low}C${side},${y2 - 14} ${x2},${y2 - 26} ${x2},${y2}`, x: side, y: (y1 + y2) / 2 };
  }
  const side = Math.max(from.x, to.x) + WIDTH + 24; // upwards, so around the outside
  return { d: `M${x1},${y1}C${x1},${y1 + 50} ${side},${y1 + 50} ${side},${(y1 + y2) / 2}C${side},${y2 - 50} ${x2},${y2 - 50} ${x2},${y2}`, x: side, y: (y1 + y2) / 2 };
}

let canvases = 0;
function sheet() {
  const arrow = `arrow-${(canvases += 1)}`;
  const tips = s("defs", null, s("marker", { id: arrow, viewBox: "0 0 8 8", refX: 4, refY: 4, markerWidth: 8, markerHeight: 8, markerUnits: "userSpaceOnUse", orient: "auto" }, s("path", { d: "M0,0.5L7,4L0,7.5z" })));
  const lines = s("g"), svg = s("svg", { "aria-hidden": "true" }, tips, lines);
  return { arrow, lines, svg };
}
/** The corner to draw from, and how large the drawing is. */
function extent(spots) {
  const all = [...spots.values()];
  if (!all.length) return { x: 0, y: 0, width: WIDTH, height: HEIGHT };
  const [x, y] = ["x", "y"].map((k) => Math.min(...all.map((p) => p[k])));
  return { x, y, width: Math.max(...all.map((p) => p.x)) + WIDTH - x, height: Math.max(...all.map((p) => p.y)) + HEIGHT - y };
}
const words = (node, graph, parts) => {
  const rare = rarely(node, parts);
  return [h("b", null, h("span", null, nameOf(node, graph, parts)), rare > 0 && h("i", null, `${rare} changed`)), h("small", null, main(node, graph, parts))];
};

/** A picture of a network that cannot be changed, small enough for `height`. */
export function picture(graph, parts, { height = 220, label = "", sizes = {}, marks = {} } = {}) {
  const { arrow, lines, svg } = sheet(), spots = places(graph), tight = Object.keys(sizes).length ? 1 : 0.76, pad = 34; // without words between the rows they can stand closer
  for (const spot of spots.values()) spot.y *= tight;
  const all = extent(spots);
  const stage = h("div", { class: "net-stage" }, svg), wide = all.width + 2 * pad, high = all.height + 2 * 10;
  const at = (id) => ({ x: spots.get(id).x - all.x + pad, y: spots.get(id).y - all.y + 10 });
  for (const [a, b] of graph.edges) lines.append(s("path", { d: way(at(a), at(b), graph.nodes.filter((n) => n.id !== a && n.id !== b).map((n) => at(n.id))).d, "marker-end": `url(#${arrow})` }));
  for (const node of graph.nodes) {
    const spot = at(node.id);
    stage.append(h("div", { class: `net-node of-${parts[node.kind].group}`, style: { left: `${spot.x}px`, top: `${spot.y}px` } }, h("div", { class: "net-box" }, words(node, graph, parts), marks[node.id] && markOf())));
    if (sizes[node.id] && after(graph, node.id).length) stage.append(h("span", { class: "net-size", style: { left: `${spot.x + WIDTH / 2 + 8}px`, top: `${spot.y + HEIGHT + 3}px` } }, sizes[node.id]));
  }
  const said = `${label ? `${label}: ` : ""}${graph.nodes.map((n) => `${nameOf(n, graph, parts)}${before(graph, n.id).length ? ` after ${before(graph, n.id).map((a) => nameOf(graph.nodes.find((o) => o.id === a), graph, parts)).join(" and ")}` : ""}${marks[n.id] ? ` (${marks[n.id]})` : ""}`).join("; ")}`;
  const room = h("div", { class: "net-room" }, stage), box = h("div", { class: "net-picture", role: "img", "aria-label": said }, room);
  Object.assign(stage.style, { width: `${wide}px`, height: `${high}px` });
  new ResizeObserver(([{ contentRect: { width } }]) => {
    if (!width) return;
    const zoom = Math.min(1, height / high, width / wide);
    stage.style.transform = `scale(${zoom})`;
    Object.assign(room.style, { width: `${wide * zoom}px`, height: `${high * zoom}px` });
  }).observe(box);
  return box;
}

const KEYS = "Arrow keys go from block to block. Enter opens the settings, C begins an arrow, Delete removes.";
/**
 * The canvas. `on` hears what somebody wants:
 * { select(ids, edge), link(from, to), move(spots), remove(), open(), key(event) }.
 * `draw` takes { graph, parts, sizes, marks, selected, edge }: sizes says what comes out of a block, marks what is wrong with it.
 */
export function canvas(on) {
  const { arrow, lines, svg } = sheet(), labels = h("div"), boxes = h("div"), hint = h("p", { class: "net-hint", role: "status" });
  const stage = h("div", { class: "net-stage" }, svg, labels, boxes), room = h("div", { class: "net-room" }, stage);
  const node = h("div", { class: "net-canvas", role: "application", "aria-label": `Drawing of the network. ${KEYS}` }, room);
  const shown = new Map(); // id: its element, which stays the same while it is on the canvas, so it keeps the focus
  let now = { graph: { nodes: [], edges: [] }, parts: {}, sizes: {}, marks: {}, selected: new Set(), edge: null };
  let spots = new Map(), corner = { x: 0, y: 0 }, zoom = 1, linking = null, active = null, holding = false;

  const where = (id, all = spots) => ({ x: all.get(id).x - corner.x, y: all.get(id).y - corner.y });
  const boxOf = (id) => shown.get(id)?.querySelector(".net-box");
  /** A point of the screen, on the drawing. */
  const point = (e) => {
    const area = stage.getBoundingClientRect();
    return { x: (e.clientX - area.left) / zoom + corner.x, y: (e.clientY - area.top) / zoom + corner.y };
  };
  const nodeAt = (e) => document.elementsFromPoint(e.clientX, e.clientY).map((n) => n.closest?.(".net-node")).find((n) => n && boxes.contains(n))?.dataset.id;
  const edgeAt = (e) => {
    const hit = document.elementsFromPoint(e.clientX, e.clientY).find((n) => n.classList?.contains("hit") && lines.contains(n));
    return hit ? now.graph.edges[Number(hit.dataset.at)] : null;
  };

  // ---- drawing

  function resize() {
    const all = extent(spots), width = Math.max(all.width + 2 * EDGE, node.clientWidth / zoom - 2), height = Math.max(all.height + 2 * EDGE, node.clientHeight / zoom - 2);
    corner = { x: Math.round(all.x + all.width / 2 - width / 2), y: all.y - EDGE };
    Object.assign(stage.style, { width: `${width}px`, height: `${height}px`, transform: `scale(${zoom})` });
    Object.assign(room.style, { width: `${width * zoom}px`, height: `${height * zoom}px` });
  }
  function connect(all = spots) {
    const same = (e) => now.edge && e[0] === now.edge[0] && e[1] === now.edge[1];
    lines.replaceChildren(...now.graph.edges.flatMap((e, i) => {
      if (!all.has(e[0]) || !all.has(e[1])) return [];
      const others = now.graph.nodes.filter((n) => !e.includes(n.id)).map((n) => where(n.id, all)), { d } = way(where(e[0], all), where(e[1], all), others);
      const tone = same(e) ? "on" : now.selected.has(e[0]) || now.selected.has(e[1]) ? "near" : "";
      return [s("path", { class: tone, d, "marker-end": `url(#${arrow})` }), s("path", { class: "hit", d, "data-at": i })];
    }));
    labels.replaceChildren(...now.graph.nodes.filter((n) => now.sizes[n.id] && after(now.graph, n.id).length).map((n) => {
      const spot = where(n.id, all);
      return h("span", { class: "net-size", style: { left: `${spot.x + WIDTH / 2 + 11}px`, top: `${spot.y + HEIGHT + 4}px` } }, now.sizes[n.id]);
    }));
  }
  function put(all = spots) {
    for (const [id, element] of shown) {
      const spot = where(id, all);
      Object.assign(element.style, { left: `${spot.x}px`, top: `${spot.y}px` });
    }
  }
  function make(id) {
    const box = h("button", { type: "button", class: "net-box", tabindex: -1, onclick: (e) => e.detail === 0 && press(id, e.shiftKey), onfocus: () => arrive(id) }); // the mouse is heard below, this is Enter from a screen reader
    const out = h("button", { type: "button", class: "net-out", tabindex: -1, "aria-hidden": "true", title: "Drag to the block that should read this", onpointerdown: (e) => pull(e, id) });
    return h("div", { class: "net-node", "data-id": id, onpointerdown: (e) => !e.target.closest(".net-out") && hold(e, id), ondblclick: () => on.open() }, box, out);
  }
  function draw(next) {
    now = { ...now, ...next };
    if (holding) return;
    const { graph, parts, selected } = now, old = { ...corner };
    spots = places(graph);
    const focused = active && shown.get(active)?.contains(document.activeElement);
    for (const [id, element] of shown) if (!spots.has(id)) {
      element.remove();
      shown.delete(id);
    }
    if (!spots.has(active)) active = [...selected].find((id) => spots.has(id)) ?? null;
    if (linking && !spots.has(linking)) linking = null;
    const order = inOrder(graph);
    for (const one of order) {
      const element = shown.get(one.id) ?? make(one.id), box = element.firstChild, name = (id) => nameOf(graph.nodes.find((n) => n.id === id), graph, parts);
      shown.set(one.id, element);
      const from = before(graph, one.id), to = after(graph, one.id), mark = now.marks[one.id], own = one.kind === "custom" && one.settings?.repeat > 1;
      element.className = `net-node of-${parts[one.kind].group} ${selected.has(one.id) ? "picked" : ""} ${mark ? mark.level : ""} ${own ? "again" : ""} ${linking === one.id ? "source" : ""}`;
      box.replaceChildren(...words(one, graph, parts), ...(mark ? [markOf()] : []));
      box.setAttribute("aria-pressed", String(selected.has(one.id)));
      box.setAttribute("aria-label", [`${nameOf(one, graph, parts)}, ${brief(one, graph, parts)}`, from.length && `reads ${from.map(name).join(" and ")}`, to.length ? `leads to ${to.map(name).join(" and ")}` : one.kind !== "output" && "leads nowhere yet", mark?.text].filter(Boolean).join(". "));
      box.tabIndex = one.id === (active ?? order[0].id) ? 0 : -1;
      element.querySelector(".net-out").hidden = one.kind === "output";
    }
    // The order of the page is the order of the drawing. Nothing that has its place already is moved, which would take the focus.
    order.forEach((one, i) => boxes.children[i] !== shown.get(one.id) && boxes.insertBefore(shown.get(one.id), boxes.children[i] ?? null));
    resize();
    put();
    connect();
    node.scrollLeft += (old.x - corner.x) * zoom;
    node.scrollTop += (old.y - corner.y) * zoom;
    if (focused && active) boxOf(active).focus({ preventScroll: true });
    say();
  }
  const say = () => {
    hint.textContent = linking ? `An arrow from ${nameOf(now.graph.nodes.find((n) => n.id === linking), now.graph, now.parts)}: choose the block that should read it. Esc stops.` : "";
    node.classList.toggle("linking", Boolean(linking));
  };
  /** Begin an arrow at a block, or stop. */
  function begin(id) {
    if (linking) shown.get(linking)?.classList.remove("source");
    linking = id;
    if (id) shown.get(id).classList.add("source");
    say();
  }
  /** Bring a block into sight. */
  function reveal(id) {
    const spot = where(id), pad = 40, [left, top, right, low] = [spot.x * zoom - pad, spot.y * zoom - pad, (spot.x + WIDTH) * zoom + pad, (spot.y + HEIGHT) * zoom + pad];
    if (left < node.scrollLeft) node.scrollLeft = left;
    else if (right > node.scrollLeft + node.clientWidth) node.scrollLeft = right - node.clientWidth;
    if (top < node.scrollTop) node.scrollTop = top;
    else if (low > node.scrollTop + node.clientHeight) node.scrollTop = low - node.clientHeight;
  }
  function arrive(id) {
    active = id;
    for (const [key, element] of shown) element.firstChild.tabIndex = key === id ? 0 : -1;
  }
  const focus = (id) => {
    if (!shown.has(id)) return;
    arrive(id);
    boxOf(id).focus({ preventScroll: true });
    reveal(id);
  };

  // ---- the mouse

  /** Take a block, or add it to those that are taken. An arrow that was begun ends here. */
  function press(id, more) {
    if (linking) {
      const from = linking;
      begin(null);
      if (from !== id) on.link(from, id);
      return;
    }
    const next = new Set(more ? now.selected : []);
    more && next.has(id) ? next.delete(id) : next.add(id);
    on.select([...next], null);
  }
  /** Follow the pointer until it is let go. `move` is only called once it has really moved. */
  function follow(event, move, end) {
    const [x, y] = [event.clientX, event.clientY];
    let going = false;
    const moved = (e) => {
      if (!going && Math.hypot(e.clientX - x, e.clientY - y) < 5) return;
      going = holding = true;
      move(e);
    };
    const done = (e) => {
      for (const [name, f] of [["pointermove", moved], ["pointerup", done], ["pointercancel", done]]) removeEventListener(name, f);
      removeEventListener("keydown", stop, true);
      holding = false;
      end(going && e.type === "pointerup", e);
    };
    const stop = (e) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      done(e);
    };
    for (const [name, f] of [["pointermove", moved], ["pointerup", done], ["pointercancel", done]]) addEventListener(name, f);
    addEventListener("keydown", stop, true);
  }
  function hold(event, id) {
    if (event.button !== 0) return;
    if (event.pointerType === "touch") return void follow(event, () => {}, (went, e) => !went && e.type === "pointerup" && press(id, false)); // a finger scrolls, and can tap
    event.preventDefault();
    boxOf(id).focus({ preventScroll: true });
    const ids = now.selected.has(id) ? [...now.selected] : [id], start = point(event);
    let next = spots;
    follow(event, (e) => {
      const to = point(e), free = (v) => (e.altKey ? v : Math.round(v / 8) * 8); // a quiet grid keeps blocks in line
      next = new Map(spots);
      for (const one of ids) next.set(one, { x: free(spots.get(one).x + to.x - start.x), y: free(spots.get(one).y + to.y - start.y) });
      put(next);
      connect(next);
    }, (went, e) => {
      if (went) return on.move(next, ids);
      put();
      connect();
      if (e.type === "pointerup") press(id, event.shiftKey || event.ctrlKey || event.metaKey);
    });
  }
  /** Draw an arrow from the lower edge of a block to another one. */
  function pull(event, id) {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const line = s("path", { class: "going", "marker-end": `url(#${arrow})` }), from = where(id);
    let over = null;
    const leave = () => {
      if (over) shown.get(over)?.classList.remove("over");
      over = null;
    };
    follow(event, (e) => {
      if (!line.isConnected) lines.append(line);
      const to = point(e);
      line.setAttribute("d", `M${from.x + WIDTH / 2},${from.y + HEIGHT}L${to.x - corner.x},${to.y - corner.y}`);
      leave();
      over = nodeAt(e) ?? null;
      if (over === id) over = null;
      if (over) shown.get(over).classList.add("over");
    }, (went, e) => {
      const target = over;
      line.remove();
      leave();
      if (went && target) on.link(id, target);
      else if (!went && e.type === "pointerup") begin(linking === id ? null : id);
    });
  }
  /** On the empty sheet: move it, or with Shift draw a frame around blocks. */
  node.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.target.closest(".net-node") || event.pointerType === "touch") return;
    if (event.target === node && (event.offsetX > node.clientWidth || event.offsetY > node.clientHeight)) return; // its scroll bars
    event.preventDefault();
    const edge = edgeAt(event), start = point(event), [left, top] = [node.scrollLeft, node.scrollTop], frame = h("div", { class: "net-frame" });
    let inside = [];
    follow(event, (e) => {
      if (!event.shiftKey) {
        node.classList.add("moving");
        [node.scrollLeft, node.scrollTop] = [left + event.clientX - e.clientX, top + event.clientY - e.clientY];
        return;
      }
      const to = point(e), [x, y, width, height] = [Math.min(start.x, to.x), Math.min(start.y, to.y), Math.abs(to.x - start.x), Math.abs(to.y - start.y)];
      if (!frame.isConnected) stage.append(frame);
      Object.assign(frame.style, { left: `${x - corner.x}px`, top: `${y - corner.y}px`, width: `${width}px`, height: `${height}px` });
      inside = [...spots].filter(([, p]) => p.x < x + width && p.x + WIDTH > x && p.y < y + height && p.y + HEIGHT > y).map(([id]) => id);
      for (const [id, element] of shown) element.classList.toggle("picked", now.selected.has(id) || inside.includes(id));
    }, (went, e) => {
      node.classList.remove("moving");
      frame.remove();
      if (went) return event.shiftKey ? on.select([...new Set([...now.selected, ...inside])], null) : undefined;
      if (e.type !== "pointerup") return;
      if (linking) return begin(null);
      on.select([], edge);
    });
  });
  node.addEventListener("wheel", (e) => {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    scale(zoom * (e.deltaY < 0 ? 1.1 : 1 / 1.1), e);
  }, { passive: false });

  // ---- the keyboard

  /** The block that lies in a direction: along the arrows up and down, else the nearest one. */
  function toward(id, key) {
    const linked = key === "ArrowDown" ? after(now.graph, id) : key === "ArrowUp" ? before(now.graph, id) : [], here = spots.get(id);
    const [across, sign] = [key === "ArrowLeft" || key === "ArrowRight", key === "ArrowDown" || key === "ArrowRight" ? 1 : -1];
    const far = (other) => {
      const [dx, dy] = [spots.get(other).x - here.x, spots.get(other).y - here.y];
      return across ? Math.abs(dx) + 4 * Math.abs(dy) : Math.abs(dy) + 2 * Math.abs(dx);
    };
    const ahead = now.graph.nodes.map((n) => n.id).filter((other) => other !== id && sign * (across ? spots.get(other).x - here.x : spots.get(other).y - here.y) > 4);
    return (linked.length ? linked : ahead).toSorted((a, b) => far(a) - far(b))[0];
  }
  boxes.addEventListener("keydown", (e) => {
    const id = active, taken = () => {
      e.preventDefault();
      e.stopPropagation();
    };
    if (!id || !shown.get(id)?.contains(e.target)) return;
    if (e.key === "Escape" && linking) {
      taken();
      return begin(null);
    }
    if (e.key.startsWith("Arrow") && e.altKey) {
      taken();
      const [dx, dy] = { ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16] }[e.key], ids = now.selected.has(id) ? [...now.selected] : [id], next = new Map(spots);
      for (const one of ids) next.set(one, { x: spots.get(one).x + dx, y: spots.get(one).y + dy });
      return on.move(next, ids);
    }
    if (e.key.startsWith("Arrow") || e.key === "Home" || e.key === "End") {
      taken();
      const order = [...boxes.children].map((n) => n.dataset.id), next = e.key === "Home" ? order[0] : e.key === "End" ? order.at(-1) : toward(id, e.key);
      if (!next) return undefined;
      focus(next);
      if (!linking) on.select(e.shiftKey ? [...new Set([...now.selected, next])] : [next], null);
      return undefined;
    }
    if (e.key === "Enter" || e.key === " ") {
      taken();
      if (linking || e.key === " ") return press(id, !linking);
      if (!now.selected.has(id)) on.select([id], null);
      return on.open();
    }
    if (["+", "=", "-"].includes(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) {
      taken();
      return scale(e.key === "-" ? zoom / 1.2 : zoom * 1.2);
    }
    if (e.key.toLowerCase() === "c" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      taken();
      return begin(linking ? null : id);
    }
    return undefined;
  });
  boxes.addEventListener("keyup", (e) => e.key === " " && e.preventDefault()); // Firefox would click once more

  // ---- size

  function scale(next, at = null) {
    const area = node.getBoundingClientRect(), x = at ? at.clientX - area.left : node.clientWidth / 2, y = at ? at.clientY - area.top : node.clientHeight / 2;
    const [px, py] = [(node.scrollLeft + x) / zoom + corner.x, (node.scrollTop + y) / zoom + corner.y];
    zoom = Math.max(0.2, Math.min(1.6, next));
    resize();
    put();
    connect();
    [node.scrollLeft, node.scrollTop] = [(px - corner.x) * zoom - x, (py - corner.y) * zoom - y];
    share.textContent = `${Math.round(100 * zoom)}%`;
  }
  const share = h("span", { class: "net-share" }, "100%");
  /** Show all of it, but not smaller than can be read when `least` is given. */
  function fit(least = 0.2) {
    const all = extent(spots);
    if (!node.clientWidth) return;
    scale(Math.max(least, Math.min(1, node.clientWidth / (all.width + 2 * EDGE), node.clientHeight / (all.height + 2 * EDGE))));
    node.scrollLeft = (node.scrollWidth - node.clientWidth) / 2;
    if (least > 0.2) node.scrollTop = 0;
  }
  let seen = false;
  new ResizeObserver(() => {
    if (!node.clientWidth) return;
    if (!seen) fit(0.7);
    else {
      resize();
      put();
      connect();
    }
    seen = true;
  }).observe(node);
  const tools = h("div", { class: "net-zoom", role: "group", "aria-label": "Size of the drawing" }, button("−", () => scale(zoom / 1.2), "", { "aria-label": "Smaller", title: "Smaller" }), share, button("+", () => scale(zoom * 1.2), "", { "aria-label": "Larger", title: "Larger" }), button("Show all", () => fit()));

  /** Carry something new from the list of blocks to the canvas. `drop({edge, spot})` hears where it was let go. */
  function carry(event, name, drop) {
    if (event.button !== 0 || event.pointerType === "touch") return;
    const ghost = h("div", { class: "net-ghost" }, name);
    let hit = null;
    const over = (e) => {
      const area = node.getBoundingClientRect();
      return e.clientX > area.left && e.clientX < area.right && e.clientY > area.top && e.clientY < area.bottom;
    };
    follow(event, (e) => {
      e.preventDefault();
      if (!ghost.isConnected) document.body.append(ghost);
      Object.assign(ghost.style, { left: `${e.clientX + 10}px`, top: `${e.clientY + 10}px` });
      hit = over(e) ? edgeAt(e) : null;
      for (const path of lines.querySelectorAll(".hit")) path.previousSibling.classList.toggle("drop", now.graph.edges[Number(path.dataset.at)] === hit);
      node.classList.toggle("over", over(e));
    }, (went, e) => {
      ghost.remove();
      node.classList.remove("over");
      connect();
      if (!went) return;
      const quiet = (c) => c.stopImmediatePropagation(); // the click that may follow is part of this
      addEventListener("click", quiet, true);
      setTimeout(() => removeEventListener("click", quiet, true));
      if (over(e)) drop({ edge: hit, spot: { x: Math.round(point(e).x - WIDTH / 2), y: Math.round(point(e).y - HEIGHT / 2) } });
    });
  }
  return { node, hint, tools, draw, focus, reveal, fit, carry, begin, spots: () => spots, get active() { return active; } };
}
