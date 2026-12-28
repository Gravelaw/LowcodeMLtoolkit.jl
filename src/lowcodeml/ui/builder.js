// The choices behind a query: tables, columns or summaries, conditions, order. They hold what somebody chose, also
// while it is not finished. The server turns them into SQL and reads them back from it (queries.py).
import { button, checkbox, h, input, num, plural, select, steady, step, tick } from "./core.js";
import { columnPicker } from "./columns.js";

export const SUMMARIES = { average: "average", total: "total", lowest: "lowest", highest: "highest", median: "median", spread: "spread (SD)", different: "how many different", most_common: "most common" };
const CONDITIONS = {
  text: { is: "is", not: "is not", in: "is one of", none: "is none of", contains: "contains", starts: "starts with", ends: "ends with", blank: "is blank", filled: "is not blank" },
  number: { is: "is", not: "is not", more: "is more than", least: "is at least", less: "is less than", most: "is at most", between: "is between", in: "is one of", none: "is none of", blank: "is blank", filled: "is not blank" },
  date: { is: "is on", more: "is after", least: "is on or after", less: "is before", most: "is on or before", between: "is between", not: "is not on", blank: "is blank", filled: "is not blank" },
  "yes/no": { yes: "is yes", no: "is no", blank: "is blank", filled: "is not blank" },
};
CONDITIONS.datetime = CONDITIONS.date;
CONDITIONS.time = { ...CONDITIONS.date, is: "is at", least: "is at or after", most: "is at or before", not: "is not at" };
const SUMMARY_CONDITIONS = { more: "is more than", least: "is at least", less: "is less than", most: "is at most", between: "is between", is: "is" };
const PER = { "": "each date", day: "day", week: "week", month: "month", quarter: "quarter", year: "year" };
const DOWN = { number: ["lowest first", "highest first"], text: ["A to Z", "Z to A"], date: ["oldest first", "newest first"], "yes/no": ["no first", "yes first"] };
DOWN.datetime = DOWN.date;
DOWN.time = ["earliest first", "latest first"];

export const fresh = (table, more = {}) => ({ table, joins: [], show: "rows", columns: null, distinct: false, match: "all", filters: [], groups: [], measures: [], having: [], sort: [], limit: null, ...more });
const key = (pair) => JSON.stringify(pair ?? "");

/**
 * on: { change(): something was chosen, values(table, column), link(table, to): a promise of {to, on}, restart() }.
 * Returns { parts: the steps for the left panel, show(recipe, kinds), learn(kinds), fits(links), rest(words), recipe() }.
 */
export function builder(app, on) {
  const { tables } = app.view, names = Object.keys(tables);
  let q = fresh(names[0]), kinds = {}, fits = { average: [] }, links = [], named = new Map();
  const body = () => h("div", { class: "form" }), [from, what, rows, order] = [body(), body(), body(), body()];
  const resting = h("div", { class: "part", hidden: true });
  const steps = [["Tables", from], ["What to show", what], ["Which rows", rows], ["Order and number", order]].map(([title, inside], i) => h("div", { class: "part" }, step(i + 1, title, "…"), inside));

  const used = () => [q.table, ...q.joins.map((j) => j.table)], many = () => q.joins.length > 0;
  const kindOf = (pair) => (pair && kinds[pair[0]]?.[pair[1]]) || "text";
  const all = () => used().flatMap((t) => Object.keys(kinds[t] ?? {}).map((c) => [t, c]));
  const words = ([t, c]) => (many() ? `${c} (${t})` : c);
  /** `shape`: other controls are needed now, so the steps are drawn again. */
  function change(shape = true) {
    if (shape) draw();
    on.change();
  }

  // ---- small parts

  const choose = (label, pair, pick, { only = () => true, first = "Choose a column…" } = {}) => {
    const pairs = all().filter((p) => only(kindOf(p)));
    return select([...(pair ? [] : [[key(null), first]]), ...pairs.map((p) => [key(p), words(p)])], key(pair), (v) => pick(JSON.parse(v) || null), { "aria-label": label });
  };
  const without = (list, line) => list.splice(list.indexOf(line), 1);
  const line = (list, one, name, ...inside) => h("div", { class: "query-line" }, h("div", null, inside), button("×", () => {
    without(list, one);
    change();
  }, "text", { "aria-label": `Remove ${name}`, title: "Remove" }));
  const more = (label, act) => h("div", null, button(`+ ${label}`, () => {
    act();
    change();
  }, "text"));

  // ---- 1: tables

  function drawFrom() {
    const others = names.filter((n) => !used().includes(n));
    from.replaceChildren(...[
      h("label", { class: "field" }, h("span", { class: "unseen" }, "Table"), select(names.filter((n) => n === q.table || !used().includes(n)), q.table, (table) => {
        q = fresh(table);
        change();
      })),
      ...q.joins.map(drawJoin),
      others.length > 0 && select([["", "+ Add columns of another table…"], ...others], "", async (table) => {
        const there = used(), join = { table, to: there[0], on: [], keep: "all" };
        q.joins.push(join);
        change();
        const { to, on: pairs } = await on.link(table, there);
        if (!q.joins.includes(join) || join.on.length) return;
        Object.assign(join, { to, on: pairs });
        change();
      }, { "aria-label": "Add another table" }),
    ].filter(Boolean));
  }
  function drop(table) {
    // What hangs on this table goes with it.
    const gone = new Set([table]);
    for (const j of q.joins) if (gone.has(j.to)) gone.add(j.table);
    const stays = (x) => !x.column || !gone.has(x.column[0]);
    q.joins = q.joins.filter((j) => !gone.has(j.table));
    for (const part of ["filters", "groups", "measures", "sort"]) q[part] = q[part].filter(stays);
    q.columns = q.columns?.filter(([t]) => !gone.has(t)) ?? null;
  }
  function drawJoin(join) {
    const nears = used().slice(0, used().indexOf(join.table)), mine = Object.keys(kinds[join.table] ?? {}), near = Object.keys(kinds[join.to] ?? {});
    const pairs = join.on.length ? join.on : [["", ""]], fit = links.find((l) => l.table === join.table && l.to === join.to);
    const set = (i, side, v) => {
      const next = pairs.map((p) => [...p]);
      next[i][side] = v;
      if (!next[i][1 - side] && (side ? near : mine).includes(v)) next[i][1 - side] = v;
      join.half = next;
      if (next.every(([a, b]) => a && b)) Object.assign(join, { on: next, half: null });
      change();
    };
    const shown = join.half ?? pairs;
    const repeats = fit?.most > 1;
    return h("div", { class: "query-table" },
      h("div", { class: "row" }, h("b", null, join.table), button("Remove", () => {
        drop(join.table);
        change();
      }, "text", { "aria-label": `Remove the table ${join.table}` })),
      nears.length > 1 && h("label", { class: "field" }, h("span", null, "Belongs to"), select(nears, join.to, async (to) => {
        Object.assign(join, { to, on: [], half: null });
        change();
        const found = await on.link(join.table, [to]);
        if (!q.joins.includes(join)) return;
        if (join.to === to && !join.on.length) join.on = found.on;
        change();
      })),
      h("small", null, `Rows belong together where ${join.to} = ${join.table}:`),
      shown.map(([a, b], i) => h("div", { class: "match" }, select([...(a ? [] : [["", "Choose…"]]), ...near], a, (v) => set(i, 0, v), { "aria-label": `Column of ${join.to}, link ${i + 1}` }), h("span", null, "="),
        select([...(b ? [] : [["", "Choose…"]]), ...mine], b, (v) => set(i, 1, v), { "aria-label": `Column of ${join.table}, link ${i + 1}` }),
        shown.length > 1 && button("Remove", () => {
          Object.assign(join, { on: shown.toSpliced(i, 1).filter(([x, y]) => x && y), half: null });
          change();
        }, "text", { "aria-label": `Remove link ${i + 1}` }))),
      join.on.length > 0 && !join.half && more("Also where…", () => { join.half = [...join.on, ["", ""]]; }),
      tick(`Keep rows of ${join.to} without a match`, checkbox(join.keep === "all", { onchange: (e) => {
        join.keep = e.target.checked ? "all" : "matching";
        change(false);
      } })),
      fit && h("small", { class: fit.matched && !repeats ? "" : "warn", role: "status" }, !fit.matched ? `No row of ${join.to} finds a match. Choose other columns.` : `${num(fit.matched)} of ${plural(fit.rows, "row")} of ${join.to} find a match.${repeats ? ` One can have up to ${num(fit.most)} in ${join.table}, so its rows are repeated.` : ""}`));
  }

  /** What to say beside the result when a summary counts rows more than once, because a link repeats them. */
  function twice() {
    if (q.show !== "groups") return [];
    /** A table that repeats the rows of this one, directly or over others. */
    const repeater = (table, from = null) => {
      for (const j of q.joins) {
        const next = j.table === table ? j.to : j.to === table ? j.table : null, fit = links.find((l) => l.table === j.table && l.to === j.to);
        if (!next || next === from || !fit) continue;
        if ((j.to === table ? fit.most : fit.most_back) > 1) return next;
        const far = repeater(next, table);
        if (far) return far;
      }
      return null;
    };
    const summed = q.measures.filter((m) => ["average", "total", "median", "spread"].includes(m.how) && m.column);
    return [...new Set(summed.map((m) => m.column[0]))].flatMap((table) => {
      const by = repeater(table), what = summed.filter((m) => m.column[0] === table).map(called);
      return by ? [`One row of ${table} is there once for each of its rows in ${by}, so the ${what.join(" and the ")} ${what.length > 1 ? "count" : "counts"} it more than once. To count it once, leave ${by} out, or use Combine tables, start from ${table} and summarize ${by}.`] : [];
    });
  }

  // ---- 2: columns, or summaries per group

  function drawWhat() {
    const radio = (value, label, hint) => tick([label, h("br"), h("small", null, hint)], h("input", { type: "radio", name: "query-show", checked: q.show === value, onchange: () => {
      q.show = value;
      if (value === "groups" && !q.measures.length) q.measures.push({ how: "rows", column: null });
      change();
    } }));
    what.replaceChildren(h("fieldset", { "aria-label": "What to show" }, radio("rows", "Rows", "Each row on a line of its own"), radio("groups", "A summary", "Counts, totals and averages, for example per city")),
      ...(q.show === "rows" ? drawColumns() : drawGroups()).filter(Boolean));
  }
  function drawColumns() {
    const pairs = all(), name = ([t, c]) => (many() ? `${t}.${c}` : c), of = new Map(pairs.map((p) => [name(p), p]));
    const every = tick(`All ${pairs.length} columns`, checkbox(!q.columns, { onchange: (e) => {
      q.columns = e.target.checked ? null : [];
      change();
    } }));
    if (!q.columns) return [every];
    const picker = columnPicker("Columns", [...of.keys()], q.columns.map(name));
    picker.addEventListener("change", () => {
      q.columns = picker.chosen.map((n) => of.get(n));
      on.change();
    });
    return [every, picker, tick("Leave out lines that are the same", checkbox(q.distinct, { onchange: (e) => {
      q.distinct = e.target.checked;
      change(false);
    } }))];
  }
  function drawGroups() {
    const per = (g) => ["date", "datetime"].includes(kindOf(g.column)) && g.column && select(Object.entries(PER), g.per ?? "", (v) => {
      g.per = v || null;
      delete g.name;
      change();
    }, { "aria-label": `${g.column[1]} per` });
    return [
      h("h3", null, "One line per"),
      ...q.groups.map((g) => line(q.groups, g, "this group", choose("Group by", g.column, (column) => {
        Object.assign(g, { column, per: ["date", "datetime"].includes(kindOf(column)) ? "month" : null, name: undefined });
        change();
      }), per(g))),
      !q.groups.length && h("small", null, "Without a group there is one line for all rows."),
      more(q.groups.length ? "And also per…" : "Choose a column", () => q.groups.push({ column: null, per: null })),
      h("h3", null, "Show for each"),
      ...q.measures.map((m) => {
        const fitting = m.column ? fits[kindOf(m.column)] ?? [] : Object.keys(SUMMARIES);
        return line(q.measures, m, "this summary", select([["rows", "number of rows"], ...Object.entries(SUMMARIES).filter(([k]) => fitting.includes(k))], m.how, (how) => {
          Object.assign(m, { how, column: how === "rows" ? null : m.column, name: undefined });
          change();
        }, { "aria-label": "Summary" }), m.how !== "rows" && choose("Column to summarize", m.column, (column) => {
          Object.assign(m, { column, name: undefined });
          change();
        }, { only: (kind) => fits[kind]?.includes(m.how) }), m.name && h("small", null, `called ${m.name}`));
      }),
      more("Another summary", () => q.measures.push({ how: "average", column: null })),
    ];
  }

  // ---- 3: conditions

  /** The value of a condition: a box, two boxes, a date, or the values that are there to tick. */
  function values(test, kind) {
    const set = (i, v) => {
      test.values = Object.assign([...test.values], { [i]: v.trim() });
      change(false);
    };
    const picked = { date: "date", datetime: "date", time: "time" }[kind];
    const box = (i, label) => input(test.values[i] ?? "", { type: picked ?? "text", inputmode: kind === "number" ? "decimal" : null, placeholder: picked ? null : label, "aria-label": label, oninput: (e) => set(i, e.target.value) });
    if (["blank", "filled", "yes", "no"].includes(test.is) || kind === "yes/no") return null;
    if (test.is === "between") return h("div", { class: "match" }, box(0, "From"), h("span", null, "and"), box(1, "To"));
    if (["in", "none"].includes(test.is)) {
      const place = h("div", { class: "form" }), listed = (known) => {
        const rest = h("textarea", { rows: 2, "aria-label": "Other values, one per line", placeholder: "Other values, one per line", value: test.values.filter((v) => !known.some((k) => k.value === v)).join("\n") });
        const boxes = known.map((k) => checkbox(test.values.includes(k.value), { value: k.value }));
        const read = () => {
          test.values = [...boxes.filter((b) => b.checked).map((b) => b.value), ...rest.value.split("\n").map((v) => v.trim()).filter(Boolean)];
          change(false);
        };
        for (const node of [...boxes, rest]) node.addEventListener("input", read);
        place.replaceChildren(...[known.length > 0 && h("div", { class: "choices" }, known.map((k, i) => h("div", { class: "option" }, tick(k.value, boxes[i]), h("small", null, num(k.rows))))), rest].filter(Boolean));
      };
      listed([]);
      on.values(...test.column).then(({ values: known }) => place.contains(document.activeElement) || listed(known)).catch(() => {});
      return place;
    }
    const one = box(0, "Value");
    if (kind === "text" && ["is", "not"].includes(test.is)) {
      const listId = `values-${Math.random().toString(36).slice(2, 8)}`, known = h("datalist", { id: listId });
      one.setAttribute("list", listId);
      on.values(...test.column).then(({ values: found }) => known.replaceChildren(...found.map((v) => h("option", { value: v.value })))).catch(() => {});
      return [one, known];
    }
    return one;
  }
  function drawTest(test) {
    const kind = kindOf(test.column), options = CONDITIONS[kind];
    return line(q.filters, test, "this condition", choose("Column to look at", test.column, (column) => {
      const next = CONDITIONS[kindOf(column)], keeps = kindOf(column) === kind && column && test.column;
      Object.assign(test, { column, is: keeps ? test.is : Object.keys(next)[0], values: [] });
      change();
    }), test.column && select(Object.entries(options), test.is, (is) => {
      const lists = (x) => ["in", "none"].includes(x);
      if (lists(is) !== lists(test.is) && lists(test.is)) test.values = test.values.slice(0, 1);
      test.is = is;
      change();
    }, { "aria-label": "Condition" }), test.column && values(test, kind));
  }
  function drawRows() {
    const groups = q.show === "groups";
    rows.replaceChildren(...[
      q.filters.length > 1 && select([["all", "All of these hold"], ["any", "At least one of these holds"]], q.match, (match) => {
        q.match = match;
        change(false);
      }, { "aria-label": "How conditions go together" }),
      ...q.filters.map(drawTest),
      !q.filters.length && h("small", null, "All rows, until you add a condition."),
      more("Add a condition", () => q.filters.push({ column: null, is: "is", values: [] })),
      groups && q.having.length > 0 && h("h3", null, "Keep only lines where"),
      ...(groups ? q.having : []).map((test) => line(q.having, test, "this condition", select(finishedMeasures().map((m) => [String(q.measures.indexOf(m)), called(m)]), String(q.measures.indexOf(test.of)), (i) => {
        test.of = q.measures[i];
        change(false);
      }, { "aria-label": "Summary to look at" }), select(Object.entries(SUMMARY_CONDITIONS), test.is, (is) => {
        test.is = is;
        change();
      }, { "aria-label": "Condition" }), values(test, "number"))),
      groups && finishedMeasures().length > 0 && more("Condition on a summary", () => q.having.push({ of: finishedMeasures()[0], is: "more", values: [] })),
    ].filter(Boolean));
  }

  // ---- 4: order

  const finishedMeasures = () => q.measures.filter((m) => m.how === "rows" || m.column);
  const finishedGroups = () => q.groups.filter((g) => g.column);
  const called = (x) => (x.how === "rows" ? "number of rows" : x.how ? `${SUMMARIES[x.how]} of ${words(x.column)}` : `${words(x.column)}${x.per ? ` per ${PER[x.per]}` : ""}`);
  function drawOrder() {
    const groups = q.show === "groups", results = [...finishedGroups(), ...finishedMeasures()];
    const limit = input(q.limit ?? "", { type: "number", min: 1, step: 1, placeholder: "all", oninput: () => {
      q.limit = Number(limit.value) >= 1 ? Math.floor(Number(limit.value)) : null;
      change(false);
    } });
    const lines = q.sort.filter((s) => (groups ? s.of : !s.of)).map((s) => {
      const kind = !groups ? kindOf(s.column) : !s.of.how ? kindOf(s.of.column) : ["lowest", "highest", "most_common"].includes(s.of.how) ? kindOf(s.of.column) : "number";
      return line(q.sort, s, "this order", groups ? select(results.map((r, i) => [String(i), called(r)]), String(results.indexOf(s.of)), (i) => {
        s.of = results[i];
        change();
      }, { "aria-label": "Sort by" }) : choose("Sort by", s.column, (column) => {
        s.column = column;
        change();
      }), (groups || s.column) && select(DOWN[kind].map((w, i) => [String(i), w]), s.down ? "1" : "0", (v) => {
        s.down = v === "1";
        change(false);
      }, { "aria-label": "Direction" }));
    });
    order.replaceChildren(...lines, more(lines.length ? "Then by…" : "Sort by…", () => q.sort.push(groups ? { of: results.at(-1), down: true } : { column: null, down: false })),
      h("label", { class: "field" }, h("span", null, "At most this many lines"), limit));
  }

  function draw() {
    const results = [...q.groups, ...q.measures];
    q.sort = q.sort.filter((s) => !s.of || results.includes(s.of));
    q.having = q.having.filter((x) => q.measures.includes(x.of));
    for (const [part, make] of [[from, drawFrom], [what, drawWhat], [rows, drawRows], [order, drawOrder]]) steady(part, make);
    summed();
  }
  /** What a folded step says about itself. */
  function summed() {
    const counted = (n, one) => (n ? plural(n, one) : null), picked = finishedGroups(), said = [
      used().join(", "),
      q.show === "rows" ? (q.columns ? plural(q.columns.length, "column") : "All columns") : picked.length ? `A summary per ${picked.map((g) => g.column[1]).join(", ")}` : "A summary of all rows",
      counted(q.filters.length + (q.show === "groups" ? q.having.length : 0), "condition") ?? "All rows",
      [counted(q.sort.length, "sorting"), q.limit && `at most ${plural(q.limit, "line")}`].filter(Boolean).join(", ") || "As they come",
    ];
    steps.forEach((part, i) => { part.querySelector(".chosen").textContent = said[i]; });
  }

  return {
    parts: [resting, ...steps],
    /** Show the choices of a query that was read. */
    show(recipe, known) {
      kinds = { ...kinds, ...known };
      q = fresh(recipe.table, recipe);
      named = new Map((recipe.names ?? []).map((n, i) => [key(recipe.columns[i]), n]));
      const results = [...q.groups, ...q.measures];
      q.sort = q.sort.map((s) => (s.result === undefined ? s : { of: results[s.result], down: s.down }));
      q.having = q.having.map(({ measure, ...rest }) => ({ of: q.measures[measure], ...rest }));
      q.filters = q.filters.map((f) => (kindOf(f.column) === "yes/no" && f.is === "is" ? { ...f, is: f.values[0], values: [] } : f));
      this.rest(null);
      draw();
    },
    /** What the columns of the tables hold. New controls may need it. */
    learn(known) {
      const news = Object.keys(known).some((t) => !kinds[t]);
      kinds = { ...kinds, ...known };
      if (news) draw();
    },
    allow(given) { fits = given; draw(); },
    fits(found) {
      if (JSON.stringify(found) === JSON.stringify(links)) return;
      links = found;
      steady(from, drawFrom);
    },
    /** The choices cannot be used now, and why. Null brings them back. */
    rest(why, again = true) {
      resting.hidden = why === null;
      for (const part of steps) part.hidden = why !== null;
      if (why !== null) q = fresh(q.table); // so that an answer that comes late finds nothing to change
      if (why !== null) resting.replaceChildren(h("h2", null, "Written by hand"), h("p", null, why), ...(again ? [h("div", null, button("Start again with choices", on.restart))] : []));
    },
    twice: () => (resting.hidden ? twice() : []),
    get resting() { return !resting.hidden; },
    get used() { return used(); },
    /** The lines between the tables, for the diagram. */
    get joins() { return q.joins; },
    relink(table, to, pairs) {
      const join = q.joins.find((j) => j.table === table);
      Object.assign(join, { to, on: pairs, half: null });
      change();
    },
    columns: (table) => Object.keys(kinds[table] ?? {}),
    /** What is finished, for the server. */
    recipe() {
      const groups = finishedGroups(), measures = finishedMeasures(), results = [...groups, ...measures];
      const said = (t) => ["blank", "filled", "yes", "no"].includes(t.is) || (t.values.filter(Boolean).length >= (t.is === "between" ? 2 : 1) && t.values[0]);
      const test = ({ column, is, values: v }) => (["yes", "no"].includes(is) ? { column, is: "is", values: [is] } : { column, is, values: ["blank", "filled"].includes(is) ? [] : is === "between" ? v.slice(0, 2) : ["in", "none"].includes(is) ? v : v.slice(0, 1) });
      return {
        table: q.table, joins: q.joins.map(({ table, to, on: pairs, keep }) => ({ table, to, on: pairs, keep })), show: q.show, columns: q.columns, distinct: q.distinct, match: q.match, limit: q.limit,
        names: q.columns && named.size ? q.columns.map((c) => named.get(key(c)) ?? null) : null,
        filters: q.filters.filter((t) => t.column && said(t)).map(test),
        groups: groups.map(({ column, per, name }) => ({ column, per, name })), measures: measures.map(({ how, column, name }) => ({ how, column, name })),
        having: q.show === "groups" ? q.having.filter((t) => measures.includes(t.of) && said(t)).map((t) => ({ ...test(t), column: undefined, measure: measures.indexOf(t.of) })) : [],
        sort: q.show === "groups" ? q.sort.filter((s) => results.includes(s.of)).map((s) => ({ result: results.indexOf(s.of), down: s.down })) : q.sort.filter((s) => s.column).map(({ column, down }) => ({ column, down })),
      };
    },
  };
}
