// Cleaning a table by pointing at it: rows chosen by a click on their values, one value that is wrong in one row, and
// the order of the columns. The page around it is in pages-quality.js, the other fixes are in pages-clean.js.
import { asStored, button, field, h, input, notice, num, plural, problem, select, tell } from "./core.js";
import { formulaName, pickOne, refuse } from "./pages-clean.js";

// ---- rows chosen by their values

/** What a click on a mark says about a column, as words and as a part of a formula. */
const asTest = (kind, one) => {
  if (one.blank) return ["blank", (c) => `is_missing(${c})`];
  if ("from" in one) return [one.words, (c) => `(${c} >= ${one.from} and ${c} ${one.last ? "<=" : "<"} ${one.to})`];
  const value = kind === "yes/no" ? (one.is === "true" ? "True" : "False") : kind === "number" ? String(Number(one.is)) : JSON.stringify(one.is);
  return [kind === "yes/no" ? (one.is === "true" ? "yes" : "no") : one.is === "" ? "empty" : one.is, (c) => `${c} == ${value}`];
};
/** The marks of a drawing as something to choose rows by. Months and weeks of dates are not exact, so they are none. */
export const marksOf = (f, kind) => ({
  top: (value) => ["text", "yes/no", "number"].includes(kind) && { is: value },
  bin: (from, to, words) => typeof from === "number" && { from, to, last: to === f.histogram.edges.at(-1), words },
});

/**
 * The rows that somebody chose by their values. Values of one column stand beside each other, columns narrow the choice.
 * `changed` draws the page again after each click.
 */
export function chosenRows(app, name, kinds, held, changed) {
  const tests = () => [...held].map(([column, all]) => [column, all.map((one) => asTest(kinds()[column], one))]);
  const formula = () => tests().map(([column, all]) => {
    const each = all.map(([, make]) => make(formulaName(app, column)));
    return each.length > 1 ? `(${each.join(" or ")})` : each[0];
  }).join(" and ");
  const words = () => tests().map(([column, all]) => `${column} is ${all.map(([text]) => text).join(" or ")}`).join(" and ");
  const same = (a, b) => a.blank === b.blank && a.is === b.is && a.from === b.from && a.to === b.to;
  let count = null, asked = 0;
  const box = h("div", { class: "chosen-rows", role: "group", "aria-label": "Chosen rows" });
  const take = (column, one) => {
    const rest = held.get(column).filter((o) => o !== one);
    rest.length ? held.set(column, rest) : held.delete(column);
    refresh();
  };
  function draw() {
    if (!held.size) return box.replaceChildren();
    const few = [...held].flatMap(([column, all]) => all.map((one, i) => h("span", { class: "chip" }, `${column} is ${tests().find(([c]) => c === column)[1][i][0]}`, button("×", () => take(column, one), "text", { "aria-label": `Take away ${column} is ${tests().find(([c]) => c === column)[1][i][0]}` }))));
    const said = h("p", { role: "status" }, count?.error ? problem(count.error) : count ? h("b", null, `${num(count.rows)} of ${plural(count.of, "row")} chosen`) : "Counting the rows…");
    const some = count && !count.error && count.rows > 0, all = some && count.rows === count.of;
    return box.replaceChildren(...[h("div", { class: "row" }, h("h3", null, "Chosen rows"), button("Clear", clear, "text")), h("div", { class: "chips" }, few), said,
      some && !all && h("div", { class: "row" }, button(`Keep only ${count.rows === 1 ? "this one" : `these ${num(count.rows)}`}…`, () => changed("keep")), button(count.rows === 1 ? "Remove it…" : `Remove these ${num(count.rows)}…`, () => changed("remove"))),
      some && h("small", null, `A fix below changes only ${count.rows === 1 ? "this row" : "these rows"}. ${count.note.includes("test rows") ? "Test rows are not counted here. " : ""}In a new file it applies to the rows that fit ${held.size > 1 ? "these conditions" : "this condition"} then.`)].filter(Boolean));
  }
  async function refresh() {
    const mine = ++asked;
    count = null;
    draw();
    changed();
    if (!held.size) return;
    try {
      const seen = await app.act("count_where", { table: name, where: formula() });
      if (mine !== asked) return;
      count = seen;
      tell(`${num(seen.rows)} of ${plural(seen.of, "row")} chosen: ${words()}.`);
    } catch (error) {
      if (mine !== asked) return;
      count = { error };
    }
    draw();
    changed();
  }
  function clear() {
    held.clear();
    refresh();
  }
  return {
    node: box, begin: () => held.size && refresh(), formula, words, clear, get any() { return held.size > 0; }, get rows() { return count?.rows; }, columns: () => [...held.keys()],
    add(column, one) {
      const now = held.get(column) ?? [];
      if (!now.some((o) => same(o, one))) held.set(column, [...now, one]);
      refresh();
    },
  };
}

// ---- one value of one row

/** Correct one value. The row is found by a column that names it, never by its place. */
export function cellForm(context, start) {
  const { app, name, columns, kinds, fact } = context, naming = () => columns.filter((c) => fact(c) && fact(c).unique === fact(c).count && !fact(c).missing && kinds[c] !== "yes/no" && fact(c).count > 1);
  const id = select([], "", () => look(), { required: true }), none = h("div", { class: "form", hidden: true }, notice("warn", "No column is different in every row, so nothing here says which row you mean. A row number would mean another row after sorting or in the next file."),
    h("p", null, "Put columns together that name a row only as a pair, such as the patient and the visit: ", button("Put columns together…", () => context.edit("join"), "text")));
  /** Only columns that are different in every row, once they are measured. The one with the use Id comes first. */
  const offer = () => {
    const all = naming(), measured = columns.some((c) => fact(c)), was = id.value;
    all.sort((a, b) => (context.roles[b] === "id") - (context.roles[a] === "id"));
    id.replaceChildren(...(all.length ? all : [["", measured ? "None" : "Looking at the columns…"]]).map((o) => ([].concat(o))).map(([value, words = value]) => h("option", { value }, words)));
    if (all.includes(was)) id.value = was;
    none.hidden = !measured || all.length > 0;
    look();
  };
  const which = input(start.step?.is ?? "", { required: true }), column = pickOne(context, columns, start.columns, () => look()), row = h("div", { class: "form", role: "status" });
  const now = input("", { placeholder: "Empty: a blank" }), reason = input("", { required: true, maxlength: 300 });
  let found = null, wait, asked = 0;
  const look = () => {
    const mine = ++asked;
    found = null;
    clearTimeout(wait);
    if (!id.value || !which.value.trim() || !column.value) return row.replaceChildren();
    wait = setTimeout(async () => {
      try {
        const seen = await app.act("find_cell", { table: name, id: id.value, row: which.value.trim(), column: column.value });
        if (mine !== asked) return;
        found = seen;
        const value = seen.value == null ? "blank" : asStored(seen.value);
        row.replaceChildren(...[h("p", null, `${column.value} is `, h("b", null, value), " there now."), context.fixed.includes(column.value) && notice("warn", `${column.value} is what models learn to predict. Every model that learns from this table then says that a value of it was corrected.`)].filter(Boolean));
      } catch (error) {
        if (mine === asked) row.replaceChildren(problem(error));
      }
    }, 300);
    return undefined;
  };
  which.addEventListener("input", look);
  offer();
  context.measured.then(offer);
  const read = () => {
    if (!id.value) refuse("Choose a column that names each row.");
    if (!found) refuse("Say first which row it is, and wait until its value is shown.");
    if (!reason.value.trim()) refuse("Say why the old value is wrong.");
    const value = now.value.trim();
    return { op: "cell", id: id.value, is: found.is, column: column.value, ...(found.value == null ? {} : { old: found.value }), ...(value === "" ? {} : { new: kinds[column.value] !== "number" || /^\d{1,2}:\d\d/.test(value) ? value : Number.isFinite(Number(value)) ? Number(value) : refuse(`"${value}" is not a number, and ${column.value} holds numbers.`) }), reason: reason.value.trim() };
  };
  return [read, none, h("div", { class: "two" }, field("Which column names the row", id), field("Which row", which, "The value in that column.")), field("Wrong value in", column), row, field("Right value", now), field("Why", reason, "Such as: typing error, checked in the paper form. It stands in the log beside the old value."),
    h("small", null, "Only this row changes, and only while it is there once and still holds the old value. After an update of the table with other values, nothing changes and the list of changes says so.")];
}

// ---- the order of the columns

const MANY = 300; // lines that can be dragged. In a wider table the ticked columns are moved with the buttons.

/** The columns in their order, to drag or to move with the keyboard, and those that are left out. */
export function orderForm(context) {
  const { columns } = context, picked = context.pick("Columns", columns, { hint: "Tick columns to move them, or drag a line below. Up and Down go through the lines, and with Alt they move the column." });
  let order = [...columns], out = [], dragged = null, here = 0;
  const list = h("ol", { class: "sortable", "aria-label": "Order of the columns" }), away = h("div", { class: "form" }), rest = h("small");
  const put = (names, at) => {
    const held = new Set(names), before = order.slice(0, at).filter((c) => !held.has(c)), after = order.slice(at).filter((c) => !held.has(c));
    order = [...before, ...names, ...after];
    draw();
  };
  const place = (column) => {
    tell(`${column} is number ${order.indexOf(column) + 1} of ${order.length}.`);
    enter(order.indexOf(column));
    list.dispatchEvent(new Event("change", { bubbles: true }));
  };
  /** The list is one stop of the Tab key, at the line where somebody was last. */
  const enter = (at) => {
    here = Math.max(0, Math.min(at, list.children.length - 1));
    [...list.children].forEach((l, i) => (l.firstChild.tabIndex = i === here ? 0 : -1));
    list.children[here]?.firstChild.focus();
  };
  const line = (column, i) => {
    const handle = button(column, () => enter(i), "text", { "aria-label": `${column}, number ${i + 1}`, tabindex: i === here ? 0 : -1, onkeydown: (e) => {
      const to = { ArrowUp: i - 1, ArrowDown: i + 1, Home: 0, End: order.length - 1 }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      if (!e.altKey) return enter(to);
      if (to < 0 || to >= order.length) return;
      put([column], to > i ? to + 1 : to);
      place(column);
    } });
    return h("li", { draggable: "true", "data-column": column, ondragstart: (e) => {
      dragged = column;
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", column);
    }, ondragover: (e) => {
      if (dragged === null) return;
      e.preventDefault();
      for (const l of list.children) l.classList.remove("over");
      e.currentTarget.classList.add("over");
    }, ondragend: () => {
      dragged = null;
      for (const l of list.children) l.classList.remove("over");
    }, ondrop: (e) => {
      e.preventDefault();
      if (dragged === null || dragged === column) return;
      const moved = dragged, down = order.indexOf(moved) < i;
      put([moved], down ? i + 1 : i);
      place(moved);
    } }, handle);
  };
  function draw() {
    list.replaceChildren(...order.slice(0, MANY).map(line));
    rest.textContent = order.length > MANY ? `The first ${MANY} of ${plural(order.length, "column")}. Tick others to move them.` : "";
    away.replaceChildren(...(out.length ? [h("h4", null, "Left out"), h("div", { class: "chips" }, out.map((c) => h("span", { class: "chip" }, c, button("×", () => {
      out = out.filter((o) => o !== c);
      order.push(c);
      draw();
      away.dispatchEvent(new Event("change", { bubbles: true }));
    }, "text", { "aria-label": `Put ${c} back` }))))] : []));
  }
  const ticked = (then) => () => {
    const names = picked.chosen.filter((c) => !out.includes(c));
    if (!names.length) return tell("Tick at least one column first.");
    then(names);
    list.dispatchEvent(new Event("change", { bubbles: true }));
    return undefined;
  };
  /** The ticked lines go past one neighbour. Those that stand together stay together, and none passes the end. */
  const step = (by) => ticked((names) => {
    const held = new Set(names), from = by < 0 ? [...order] : [...order].reverse();
    for (let i = 1; i < from.length; i++) if (held.has(from[i]) && !held.has(from[i - 1])) [from[i - 1], from[i]] = [from[i], from[i - 1]];
    order = by < 0 ? from : from.reverse();
    draw();
    tell(names.length === 1 ? `${names[0]} is number ${order.indexOf(names[0]) + 1} of ${order.length}.` : `${plural(names.length, "column")} moved ${by < 0 ? "up" : "down"}.`);
  });
  const tools = h("div", { class: "row" }, button("Move up", step(-1)), button("Move down", step(1)), button("Move to the start", ticked((names) => {
    put(names, 0);
    tell(`${plural(names.length, "column")} moved to the start.`);
  })), button("Move to the end", ticked((names) => {
    put(names, order.length);
    tell(`${plural(names.length, "column")} moved to the end.`);
  })), button("Leave out", ticked((names) => {
    out = [...out, ...names];
    order = order.filter((c) => !out.includes(c));
    draw();
    tell(`${plural(names.length, "column")} left out.`);
  })));
  draw();
  const read = () => {
    const stay = columns.filter((c) => !out.includes(c)), moved = order.some((c, i) => c !== stay[i]);
    if (!moved && !out.length) refuse("Move a column or leave one out first.");
    return { op: "columns", ...(moved ? { order } : {}), ...(out.length ? { leave_out: out } : {}) };
  };
  return [read, picked, tools, away, list, rest, h("small", null, "Columns of a later file that are not in this list go to the end. A column that is left out is gone from charts, SQL and files made from this table, until you undo this. Models keep the columns they learned from.")];
}

/** What a new order gives, before it is saved. */
export function columnsEffect(seen) {
  const { gone, columns_after: after, columns_before: before } = seen, stay = before.filter((c) => !gone.includes(c)), moved = after.some((c, i) => c !== stay[i]);
  return [h("p", { class: "lead" }, `${[gone.length > 0 && `${plural(gone.length, "column")} ${gone.length === 1 ? "is" : "are"} left out`, moved && "the columns get another order"].filter(Boolean).join(", and ").replace(/^t/, "T")}. No value changes.`),
    gone.length > 0 && h("p", null, `Left out: ${gone.slice(0, 20).join(", ")}${gone.length > 20 ? ` and ${gone.length - 20} more` : ""}.`),
    h("p", null, `Then: ${after.slice(0, 12).join(", ")}${after.length > 12 ? ` and ${after.length - 12} more` : ""}.`)].filter(Boolean);
}
