// Tables as boxes with lines between the columns that hold the same thing. A line is drawn with the mouse, or by
// choosing one column and then the other, which also works with the keyboard and on a touch screen.
import { button, h, namesRows, num, plural, s, sizable } from "./core.js";

const FEW = 4; // columns of a box before "Show all"

/**
 * on: { pick(key), link(key, column, key, column), unlink(key, at) }.
 * `draw` takes { boxes: [{key, title, rows, columns}], links: [{key, to, pairs, words, more, bad}], picked }. The first box is
 * the table to start from; every other box has a link, also if it has no line yet.
 */
export function diagram(on) {
  const lines = s("svg", { "aria-hidden": "true" }), lanes = h("div", { class: "lanes" }), labels = h("div");
  const board = h("div", { class: "board" }, lines, lanes, labels), says = h("p", { role: "status", class: "board-hint" });
  const open = new Set(); // boxes that show all columns
  let now = { boxes: [], links: [], picked: null }, held = null, dragged = false, waiting = null;

  const HINT = "Drag from a column to the one that holds the same thing in another table. Or click one, then the other.";
  const place = (key, column) => [...lanes.querySelectorAll(".column")].find((n) => n.dataset.key === key && n.dataset.column === column);
  /** Take hold of a column, or let go of it. */
  function hold(key, column) {
    held = key == null ? null : { key, column };
    for (const node of lanes.querySelectorAll(".column")) node.setAttribute("aria-pressed", String(node.dataset.key === key && node.dataset.column === column));
    says.textContent = held ? `Now choose the column of another table that holds the same as ${column}. Esc stops.` : HINT;
  }
  function choose(key, column) {
    if (!held || held.key === key) return held?.column === column ? hold() : hold(key, column);
    const first = held;
    hold();
    on.link(first.key, first.column, key, column);
  }

  function box({ key, title, rows, columns }, at) {
    const used = new Set(now.links.flatMap((l) => (l.key === key ? l.pairs.map(([, b]) => b) : l.to === key ? l.pairs.map(([a]) => a) : [])));
    const rank = (c) => (used.has(c) ? 0 : namesRows(c) ? 1 : 2);
    const sorted = [...columns].sort((a, b) => rank(a) - rank(b)), least = Math.max(FEW, used.size);
    const shown = open.has(key) ? sorted : sorted.slice(0, least);
    const alone = at > 0 && !now.links.find((l) => l.key === key)?.pairs.length;
    return h("div", { class: `table-box ${at === 0 ? "start" : ""} ${alone ? "alone" : ""} ${now.picked === key ? "on" : ""}`, role: "group", "aria-label": title, "data-box": key },
      at === 0 ? h("div", { class: "name" }, h("b", null, title), h("small", null, `Start, ${plural(rows, "row")}`))
        : h("button", { type: "button", class: "name", "data-key": key, "data-column": "", "aria-pressed": String(now.picked === key), onclick: () => on.pick(key) }, h("b", null, title), h("small", null, alone ? "Not linked yet" : plural(rows, "row"))),
      shown.map((column) => h("button", {
        type: "button", class: `column ${used.has(column) ? "used" : ""}`, "data-key": key, "data-column": column, "aria-pressed": "false", title: column,
        onpointerdown: (e) => drag(e, key, column),
        onclick: () => (dragged ? (dragged = false) : choose(key, column)),
      }, column)),
      columns.length > least && button(open.has(key) ? "Show fewer" : `Show all ${num(columns.length)} columns`, () => {
        open.has(key) ? open.delete(key) : open.add(key);
        draw(now);
      }, "text"));
  }

  /** Follow the mouse from one column to another. A finger scrolls the page instead, and can tap both columns. */
  function drag(event, key, column) {
    dragged = false;
    if (event.button !== 0 || event.pointerType === "touch") return;
    event.preventDefault(); // no text is selected on the way
    event.currentTarget.focus();
    const line = s("path", { class: "going" }), [x, y] = [event.clientX, event.clientY];
    const under = (e) => {
      const target = document.elementFromPoint(e.clientX, e.clientY)?.closest(".column");
      return target && board.contains(target) && target.dataset.key !== key ? target : null;
    };
    let over = null;
    const move = (e) => {
      if (!line.isConnected) {
        if (Math.hypot(e.clientX - x, e.clientY - y) < 6) return;
        lines.append(line);
        hold(key, column);
      }
      if (e.clientY < 50 || e.clientY > innerHeight - 50) scrollBy(0, e.clientY < 50 ? -15 : 15);
      const area = board.getBoundingClientRect(), start = place(key, column).getBoundingClientRect();
      const right = e.clientX > (start.left + start.right) / 2;
      line.setAttribute("d", `M${(right ? start.right : start.left) - area.left},${(start.top + start.bottom) / 2 - area.top}L${e.clientX - area.left},${e.clientY - area.top}`);
      over?.classList.remove("over");
      over = under(e);
      over?.classList.add("over");
    };
    const end = (e) => {
      for (const [name, f] of [["pointermove", move], ["pointerup", end], ["pointercancel", end]]) removeEventListener(name, f);
      over?.classList.remove("over");
      if (!line.isConnected) return;
      line.remove();
      hold();
      const target = e.type === "pointerup" && under(e);
      if (e.type === "pointerup" && document.elementFromPoint(e.clientX, e.clientY)?.closest(".column") === place(key, column)) dragged = true; // the click that follows is part of this
      if (waiting) draw(waiting);
      waiting = null;
      if (target) on.link(key, column, target.dataset.key, target.dataset.column);
    };
    for (const [name, f] of [["pointermove", move], ["pointerup", end], ["pointercancel", end]]) addEventListener(name, f);
  }

  function connect() {
    const area = board.getBoundingClientRect();
    lines.replaceChildren();
    labels.replaceChildren();
    if (!area.width) return;
    for (const { key, to, pairs, words, more, bad } of now.links) pairs.forEach(([a, b], at) => {
      const [from, till] = [place(to, a), place(key, b)].map((n) => n?.getBoundingClientRect());
      if (!from || !till) return;
      const x1 = from.right - area.left, x2 = till.left - area.left, y1 = (from.top + from.bottom) / 2 - area.top, y2 = (till.top + till.bottom) / 2 - area.top, bend = (x2 - x1) / 2;
      const tone = `${bad ? "bad" : ""} ${now.picked === key ? "on" : ""}`;
      lines.append(s("path", { class: tone, d: `M${x1},${y1}C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}` }), s("circle", { class: tone, cx: x1, cy: y1, r: 4 }), s("circle", { class: tone, cx: x2, cy: y2, r: 4 }));
      const label = h("div", { class: `on-line ${tone}` },
        h("span", { title: more }, at === 0 ? words : "and also"),
        button("×", () => on.unlink(key, at), "text", { "aria-label": `Remove the line between ${a} and ${b}`, title: "Remove this line", "data-key": key, "data-column": `line ${at}` }));
      label.style.left = `${x2 - 8}px`;
      label.style.top = `${y2}px`;
      labels.append(label);
    });
  }

  function draw(next) {
    if (lines.querySelector(".going")) return void (waiting = next); // not under someone's hand
    now = next;
    const focused = board.contains(document.activeElement) ? { ...document.activeElement.dataset } : null;
    const depth = (key, seen = 0) => {
      const link = now.links.find((l) => l.key === key);
      return !link || seen > now.links.length ? 0 : link.pairs.length ? depth(link.to, seen + 1) + 1 : 1;
    };
    const rows = [];
    // A table stands beside the one it is linked to, in the same order from top to bottom.
    const order = [], add = (key) => {
      if (order.includes(key)) return;
      order.push(key);
      for (const l of now.links) if (l.to === key && l.pairs.length) add(l.key);
    };
    now.boxes.forEach((b, i) => (i === 0 || !now.links.find((l) => l.key === b.key)?.pairs.length) && add(b.key));
    now.boxes.forEach((b) => add(b.key));
    for (const key of order) {
      const at = now.boxes.findIndex((b) => b.key === key);
      (rows[depth(key)] ??= []).push(box(now.boxes[at], at));
    }
    lanes.replaceChildren(...[...rows].map((lane) => h("div", { class: "lane" }, lane ?? [])));
    // A box farther away stands no higher than the one it is linked to, so that lines stay short.
    for (const lane of [...lanes.children].slice(2)) for (const node of lane.children) {
      const { to } = now.links.find((l) => l.key === node.dataset.box), near = lanes.querySelector(`[data-box="${CSS.escape(to)}"]`);
      const lower = near.getBoundingClientRect().top - node.getBoundingClientRect().top;
      if (lower > 0) node.style.marginTop = `${lower}px`;
    }
    hold();
    connect();
    if (focused?.key) [...board.querySelectorAll("[data-key]")].find((n) => n.dataset.key === focused.key && n.dataset.column === focused.column)?.focus({ preventScroll: true });
  }
  board.addEventListener("keydown", (e) => e.key === "Escape" && hold());
  new ResizeObserver(connect).observe(lanes);
  return { node: h("div", null, says, sizable(h("div", { class: "scroll sideways-board", role: "region", "aria-label": "Diagram of the tables" }, board), "the diagram", undefined, true)), draw };
}
