// Tables as boxes with lines between the columns that hold the same thing. A line is drawn with the mouse, or by
// choosing one column and then the other, which also works with the keyboard and on a touch screen.
import { button, h, namesRows, num, plural, s, sizable } from "./core.js";

const FEW = 4; // columns of a box before "Show all"

const NOTE = 225; // pixels that a note needs beside its table. With less room it goes under it
const OPENED = 420; // the same for a note with its details open

/**
 * on: { pick(key), link(key, column, key, column), unlink(key, at) }.
 * `draw` takes { boxes: [{key, title, rows, columns}], links: [{key, to, pairs, words, more, bad, note}], picked }. The first
 * box is the table to start from; every other box has a link, also if it has no line yet. `note` is an element that says
 * how a table fits. It stands beside its table, with a dotted line of its own colour. Without one, `words` stand on the line.
 */
export function diagram(on) {
  const lines = s("svg", { "aria-hidden": "true" }), dots = s("svg", { "aria-hidden": "true" }), lanes = h("div", { class: "lanes" }), labels = h("div");
  const board = h("div", { class: "board" }, lines, lanes, dots, labels), says = h("p", { role: "status", class: "board-hint" });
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
    // A click beside the columns chooses the table, too.
    return h("div", { class: `table-box ${at === 0 ? "start" : ""} ${alone ? "alone" : ""} ${now.picked === key ? "on" : ""}`, role: "group", "aria-label": title, "data-box": key, onclick: (e) => at > 0 && e.target === e.currentTarget && on.pick(key) },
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
        dots.append(line);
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

  /** Notes beside their tables, or under them where the window is narrow. */
  function arrange() {
    const notes = lanes.querySelectorAll(".link-note");
    board.classList.toggle("noted", notes.length > 0);
    if (!notes.length) return;
    const deep = Math.max(...[...lanes.querySelectorAll("[data-deep]")].map((n) => Number(n.dataset.deep)));
    board.classList.toggle("tight", scroller.clientWidth < 480);
    const start = lanes.querySelector(".table-box.start"), gap = parseFloat(getComputedStyle(lanes).columnGap);
    const under = scroller.clientWidth < (deep + 1) * (start.offsetWidth + gap) + NOTE;
    board.classList.toggle("under", under);
    const grid = lanes.lastElementChild;
    grid.style.gridTemplateColumns = under ? `${"var(--box) ".repeat(deep - 1)}minmax(var(--box), 1fr)` : `${"var(--box) ".repeat(deep)}minmax(0, 1fr)`;
    // An opened note holds a chart and lists, so it takes the whole width where the place beside its table is small.
    const small = grid.clientWidth - deep * (start.offsetWidth + gap) < OPENED;
    let line = 0;
    for (const table of grid.querySelectorAll(".table-box")) {
      const note = table.nextElementSibling, below = under || (small && note.querySelector(".opened") !== null);
      note.classList.toggle("below", below);
      table.style.gridArea = `${++line} / ${table.dataset.deep}`;
      note.style.gridArea = below ? `${++line} / ${under ? table.dataset.deep : 1} / auto / -1` : `${line} / ${deep + 1}`;
    }
  }

  function connect() {
    const area = board.getBoundingClientRect(), at = (node) => {
      const { left, right, top, bottom } = node.getBoundingClientRect();
      return { left: left - area.left, right: right - area.left, middle: (top + bottom) / 2 - area.top, top: top - area.top, bottom: bottom - area.top };
    };
    lines.replaceChildren();
    dots.replaceChildren();
    labels.replaceChildren();
    if (!area.width) return;
    const drawn = [];
    for (const link of now.links) link.pairs.forEach(([a, b], nr) => {
      const [from, till] = [place(link.to, a), place(link.key, b)];
      if (from && till) drawn.push({ ...link, a, b, nr, from: at(from), till: at(till) });
    });
    for (const line of drawn) {
      // Lines from one table turn at different places, the longest first, so that each can be followed.
      const { key, words, more, bad, note, a, b, nr, from, till } = line, x1 = from.right, x2 = till.left, y1 = from.middle, y2 = till.middle;
      const beside = drawn.filter((l) => l.to === line.to).sort((l, m) => Math.abs(m.till.middle - m.from.middle) - Math.abs(l.till.middle - l.from.middle));
      const turn = x1 + (x2 - x1) * (note && beside.length > 1 ? 0.1 + (0.8 * beside.indexOf(line)) / (beside.length - 1) : 0.5);
      const tone = `${bad ? "bad" : ""} ${now.picked === key ? "on" : ""}`;
      lines.append(s("path", { class: tone, d: `M${x1},${y1}C${turn},${y1} ${turn},${y2} ${x2},${y2}` }));
      dots.append(s("circle", { class: tone, cx: x1, cy: y1, r: 4 }), s("circle", { class: tone, cx: x2, cy: y2, r: 4 }));
      const label = h("div", { class: `on-line ${tone}` },
        !note && h("span", { title: more }, nr === 0 ? words : "and also"),
        button("×", () => on.unlink(key, nr), "text", { "aria-label": `Remove the line between ${a} and ${b}`, title: "Remove this line", "data-key": key, "data-column": `line ${nr}` }));
      label.style.left = `${x2 - 8}px`;
      label.style.top = `${y2}px`;
      labels.append(label);
    }
    for (const { key, note } of now.links) {
      if (!note) continue;
      const table = at(lanes.querySelector(`[data-box="${CSS.escape(key)}"]`)), box = at(note), under = note.classList.contains("below");
      const [x1, y1, x2, y2] = under ? [table.left + 24, table.bottom, table.left + 24, box.top] : [table.right, table.top + 22, box.left, box.top + 34];
      const half = (x2 - x1) / 2;
      dots.append(s("path", { class: `to-note ${note.classList.contains("warn") ? "warn" : ""}`, d: `M${x1},${y1}C${x1 + half},${y1} ${x2 - half},${y2} ${x2},${y2}` }));
    }
  }

  let wanted = null; // the table that was added last, until its answer is there
  /** Bring a table and its note into sight, inside the diagram only. */
  function reveal(key) {
    const nodes = [...lanes.querySelectorAll("[data-row]")].filter((n) => (n.dataset.box ?? n.dataset.of) === key), view = scroller.getBoundingClientRect();
    if (!nodes.length) return;
    const all = nodes.map((n) => n.getBoundingClientRect()), top = Math.min(...all.map((r) => r.top)), bottom = Math.max(...all.map((r) => r.bottom)), low = view.bottom - 24;
    if (top < view.top || bottom > low) scroller.scrollTop += Math.min(top - view.top - 8, bottom - low);
  }

  function draw(next) {
    if (dots.querySelector(".going")) return void (waiting = next); // not under someone's hand
    now = next;
    const focused = board.contains(document.activeElement) ? { of: document.activeElement.closest("[data-of]")?.dataset.of, ...document.activeElement.dataset } : null;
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
    if (now.links.some((l) => l.note)) return finish(focused, order.map((key, row) => {
      const at = now.boxes.findIndex((b) => b.key === key), node = box(now.boxes[at], at), { note } = now.links.find((l) => l.key === key) ?? {};
      for (const one of row ? [node, note] : []) Object.assign(one.dataset, { row, deep: depth(key), of: key });
      return row ? [node, note] : node;
    }));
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
    finish(focused);
  }
  /** `parts`: the first table, then each table with its note. */
  function finish(focused, parts) {
    if (parts) {
      const top = scroller.scrollTop;
      lanes.replaceChildren(parts[0], h("div", { class: "beside-start" }, parts.slice(1).flat()));
      arrange();
      scroller.scrollTop = top;
    }
    hold();
    connect();
    if (wanted) {
      reveal(wanted);
      if (!now.links.find((l) => l.key === wanted)?.waiting) wanted = null;
    }
    // A button that is gone, because it did what it said, leaves the place to the title of its note.
    const at = (key, column) => [...board.querySelectorAll("[data-key]")].find((n) => n.dataset.key === key && n.dataset.column === column);
    if (focused) (at(focused.key, focused.column) ?? at(focused.of, "note"))?.focus({ preventScroll: true });
  }
  board.addEventListener("keydown", (e) => e.key === "Escape" && hold());
  const scroller = sizable(h("div", { class: "scroll sideways-board", role: "region", "aria-label": "Diagram of the tables" }, board), "the diagram", undefined, true);
  for (const kind of ["wheel", "pointerdown", "keydown"]) scroller.addEventListener(kind, () => (wanted = null), { passive: true });
  // The first table stays in sight while the others scroll by, so its lines move along.
  let moving = false;
  scroller.addEventListener("scroll", () => {
    if (moving) return;
    moving = true;
    requestAnimationFrame(() => {
      moving = false;
      connect();
    });
  }, { passive: true });
  const sizes = new ResizeObserver(() => {
    arrange();
    connect();
  });
  sizes.observe(lanes);
  sizes.observe(scroller);
  return { node: h("div", null, says, scroller), draw, show: (key) => (wanted = key) };
}
