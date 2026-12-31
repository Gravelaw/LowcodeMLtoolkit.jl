// Combine tables: how several rows become one. One line per column with its summaries as chips, a menu that adds more, and
// the box for a summary that somebody writes.
import { beneath, button, checkbox, field, goTo, h, input, notice, num, plural, problem, section, select, steady, table, tell } from "./core.js";
import { SUMMARIES } from "./builder.js";
import { suggest } from "./formula.js";
import { pad } from "./pad.js";
import { savedDialog } from "./saved.js";
import { quoted, tokens } from "./sql-text.js";

const PAUSE = 350; // milliseconds without a key
const OVER_TIME = ["first", "last", "change", "first_to_last", "slope", "average_of", "rows_back"], ASK_TIME = ["average_of", "rows_back"]; // the last two need the moment of each row
const LABELS = ["most_common", "different", "share", "ever", "never"], DATES = ["lowest", "highest", "days_between"];
const MORE = ["percentile", "iqr", "range", "share_above", "share_below", "filled", "share_blank"], NUMBERS = ["average", "median", "total", "lowest", "highest", "spread"];
/** Those that ask for something: the words of the field, what it begins with, and how it is put. */
const ASKS = { percentile: ["Which percentile", "90", "Between 0 and 100. 50 is the median."], share_above: ["Above which number", "", "The share of the values that are higher."], share_below: ["Below which number", "", "The share of the values that are lower."],
  share: ["Of which label", "", "Written as in the table."], ever: ["Which label", "", "Yes when at least one row has it."], never: ["Which label", "", "Yes when no row has it."] };
const NAMES = { ...SUMMARIES, first: "first", last: "last", change: "last change", first_to_last: "change from first to last", slope: "trend", average_of: "average of the last ones", rows_back: "the last ones side by side", days_between: "days between first and last",
  share: "share of one label", ever: "ever", never: "never", percentile: "percentile", iqr: "middle half (IQR)", range: "range", share_above: "share above", share_below: "share below", filled: "how many values", share_blank: "share blank" };
/** Other words that somebody may look for. */
const ALSO = { average: "mean", total: "sum add", lowest: "min minimum", highest: "max maximum", spread: "sd standard deviation", different: "unique distinct count", most_common: "mode", slope: "slope per day", iqr: "quartile interquartile", filled: "count", share_blank: "missing null", percentile: "quantile", range: "max minus min" };
const WHAT = { amount: "Amount", age: "Age", temperature: "Temperature", year: "Year", place: "Place on a map", share: "Share", number: "Number", code: "Code", id: "ID", label: "Label", "yes/no": "Yes or no", date: "Date", order: "Number" };
const FUNCTIONS = { avg: "the average", sum: "the total", min: "the lowest", max: "the highest", median: "the middle value", stddev_samp: "the spread (SD)", count: "how many values", quantile_cont: "a percentile, as in quantile_cont(x, 0.9)", bool_or: "yes when it is true in one row", bool_and: "yes when it is true in all rows", corr: "how two columns go together", regr_slope: "the slope of y over x",
  nullif: "blank where both are equal, against dividing by zero", coalesce: "another value where this one is blank", date_diff: "days between two dates, as in date_diff('day', a, b)", abs: "without its sign", round: "rounded", ln: "the logarithm" };
const RESERVED = new Set(["all", "and", "as", "asc", "case", "check", "column", "default", "desc", "distinct", "else", "end", "false", "from", "group", "having", "in", "into", "is", "limit", "not", "null", "offset", "on", "only", "or", "order", "primary", "references", "select", "table", "then", "to", "true", "union", "unique", "user", "using", "when", "where", "window", "with"]);

const split = (measure) => {
  const at = measure.indexOf("=");
  return at < 0 ? [measure, ""] : [measure.slice(0, at), measure.slice(at + 1)];
};
/** What a summary is called on its chip. `kind`: that of the column. */
export function summaryWords(measure, kind, per = "") {
  const [way, value] = split(measure);
  if (kind === "date" && (way === "lowest" || way === "highest")) return way === "lowest" ? "earliest" : "latest";
  if (way === "share") return value ? `share of “${value}”` : "share of yes";
  if (way === "ever" || way === "never") return `${way} ${value ? `“${value}”` : "yes"}`;
  if (way === "slope" && per) return `trend per ${per}`;
  return value ? `${NAMES[way]} ${value}` : NAMES[way] ?? way;
}
const nameOfWay = (way, kind, per) => (ASKS[way] && !(kind === "yes/no" && LABELS.includes(way)) ? `${NAMES[way]}…` : summaryWords(way, kind, per));

/**
 * info: what the last answer said about the link, timed: whether the rows are matched by time, now: the settings { measures, own, order, rows_back, age }.
 * change(update): settings that somebody chose; suggest(): choose them anew; given(): the whole combination, for a try;
 * equation(text): begin a new column of the result; values(column): a promise of its labels.
 * Returns { node, open(column), leaveOut(name) }.
 */
export function summaryList(app, { info, now, timed, change, suggest: anew, given, equation, values }) {
  const { right, fits, other } = info.options, [one, several] = info.each, columns = Object.keys(right).filter((c) => fits[c]?.length && !now.on.some(([, b]) => b === c) && ![timed && now.dated, now.until].includes(c));
  let measures = { ...now.measures }, own = [...(now.own ?? [])], order = now.order ?? null;
  const reads = new Map(Object.entries(info.written ?? {}).map(([name, o]) => [name, o.reads])), ticked = new Set(), orders = info.orders ?? [];
  const by = () => (timed ? now.dated : order ?? info.from ?? orders[0]), per = () => (right[by()] === "number" ? `1 of ${by()}` : "day");
  const cost = h("p", { role: "status" }), brief = h("span"), rows = h("tbody"), few = h("small", { role: "status" });

  const place = (o) => reads.get(o.name)?.find((c) => columns.includes(c)) ?? columns[0];
  const counted = () => Object.values(measures).reduce((n, list) => n + list.reduce((m, x) => m + (x === "rows_back" ? back() : 1), 0), 0) + own.length;
  const send = (extra) => {
    const dated = Object.values(measures).flat().some((m) => OVER_TIME.includes(m));
    if (!timed) order = dated ? by() ?? null : null;
    several_.hidden = !side();
    change({ measures: { ...measures }, own: own.length ? own : null, order, rows_back: side() ? back() : null, ...extra });
    draw();
  };
  // As many of the last rows side by side as are typed, within what is possible.
  const many = input(now.rows_back ?? 20, { type: "number", min: 1, max: 100, onchange: () => send() }), side = () => Object.values(measures).some((m) => m.includes("rows_back"));
  const back = () => (many.value = Math.min(100, Math.max(1, Math.round(Number(many.value)) || 20)), Number(many.value));
  const several_ = h("div", { class: "row", hidden: !side() }, field("How many side by side", many, "The last one is number 1. Up to 100."), !info.picked && h("label", { class: "check" }, checkbox(now.age, { onchange: (e) => send({ age: e.target.checked }) }), h("span", null, "Add how long ago each one was")));

  const has = (c, m) => measures[c]?.includes(m), put = (c, m, on) => {
    const list = (measures[c] ?? []).filter((x) => x !== m);
    if (on) list.push(m);
    if (list.length) measures[c] = list;
    else delete measures[c];
  };
  const chip = (words, text, remove, open) => h("span", { class: "chip" }, open ? button(words, open, "text", { "aria-label": `Change ${text}` }) : words, button("×", remove, "text", { "aria-label": `Remove ${text}` }));
  function line(c) {
    const list = measures[c] ?? [], mine = own.filter((o) => place(o) === c), what = info.what?.[c], add = button("+ Add", () => open([c], add), "text", { "aria-label": `Add a summary of ${c}`, "aria-haspopup": "dialog" });
    return h("tr", { "data-column": c }, h("td", null, checkbox(ticked.has(c), { "aria-label": `Tick ${c}`, onchange: (e) => {
      e.target.checked ? ticked.add(c) : ticked.delete(c);
      some();
    } })), h("th", { scope: "row" }, c), h("td", { class: "what" }, [WHAT[what] ?? "", c === by() && (order || timed || info.from === c) ? "gives the order" : ""].filter(Boolean).join(", ")),
    h("td", null, h("div", { class: "chosen-ways" }, !list.length && !mine.length && h("small", null, "left out"),
      list.map((m) => chip(summaryWords(m, right[c], per()), `${summaryWords(m, right[c], per())} of ${c}`, () => (put(c, m, false), send()))),
      mine.map((o) => chip(o.name, `your summary ${o.name}`, () => (own = own.filter((x) => x !== o), send()), () => open([c], add, o))), add)));
  }
  const some = () => {
    changing.disabled = !ticked.size;
    changing.textContent = ticked.size ? `Change ${plural(ticked.size, "ticked column")}…` : "Change ticked columns…";
  };
  const draw = () => {
    const new_ = counted();
    brief.textContent = Object.entries(measures).filter(([, m]) => m.length).map(([c, m]) => `${c} ${m.join(", ").replaceAll("_", " ")}`).join(" · ");
    cost.textContent = `${info.left.most <= 1 ? `One row per ${one}` : `Each row of ${info.left.table} gets them`}. ${plural(new_, "new column")}${info.picked ? "" : ", and the number of rows"}.`;
    steady(rows, () => rows.replaceChildren(...columns.map(line)));
    look();
  };
  const search = input("", { type: "search", placeholder: "Find a column", "aria-label": `Find a column of ${other}`, oninput: () => look() });
  const look = () => {
    const text = search.value.trim().toLowerCase();
    let left = 0;
    for (const row of rows.children) left += !(row.hidden = Boolean(text) && !row.dataset.column.toLowerCase().includes(text));
    few.textContent = !text ? "" : left ? `${plural(left, "column")} found` : "No column has this in its name.";
  };
  const changing = button("Change ticked columns…", () => open([...ticked], changing), "text", { disabled: true, "aria-haspopup": "dialog" });

  // ---- the menu of one column, or of those that are ticked

  const menu = h("div", { popover: "auto", class: "menu summary-menu", role: "dialog" });
  let opener = null;
  const near = () => opener?.isConnected && beneath(menu, opener);
  menu.addEventListener("toggle", (e) => {
    for (const what of ["scroll", "resize"]) (e.newState === "open" ? addEventListener : removeEventListener)(what, near, true);
    if (e.newState === "closed") (opener?.isConnected ? opener : rows.querySelector(`tr[data-column="${CSS.escape(opener?.closest("tr")?.dataset.column ?? "")}"] .chosen-ways > button`))?.focus({ preventScroll: true });
  });
  function open(on, from, writing = null) {
    opener = from;
    const name = on.length === 1 ? on[0] : plural(on.length, "column");
    menu.setAttribute("aria-label", `Summaries of ${name}`);
    const finder = input("", { type: "search", placeholder: "Find a summary", "aria-label": "Find a summary", oninput: () => fill() }), body = h("div", { class: "form" }), asking = h("div");
    const can = (m) => on.some((c) => fits[c].includes(m)) && (!ASK_TIME.includes(m) || timed) && (!OVER_TIME.includes(m) || timed || orders.length > 0), wide = (m) => on.filter((c) => fits[c].includes(split(m)[0]));
    const doubt = (m) => on.map((c) => info.doubts?.[c]?.[m]).find(Boolean), asks = (m) => ASKS[m] && !(LABELS.includes(m) && on.every((c) => right[c] === "yes/no"));
    const all = (m) => wide(m).length > 0 && wide(m).every((c) => has(c, m));
    const toggle = (m) => {
      const off = all(m);
      for (const c of wide(m)) put(c, m, !off);
      send();
      fill();
      tell(`${summaryWords(m, right[on[0]], per())} ${off ? "is removed" : "is added"}`);
    };
    const ask = (m) => {
      const [label, start, hint] = ASKS[m], text = LABELS.includes(m) && right[on[0]] !== "number", known = h("datalist", { id: "labels-of-a-summary" }), box = input(start, { type: text ? "text" : "number", step: text ? null : "any", ...(text && { list: known.id }), onkeydown: (e) => {
        if (e.key === "Enter") e.preventDefault(), done();
      } });
      const done = () => {
        if (box.value.trim() === "") return box.focus();
        asking.replaceChildren();
        toggle(`${m}=${box.value.trim()}`);
      };
      asking.replaceChildren(h("div", { class: "row" }, field(label, box, hint), known, button("Add", done)));
      box.focus();
      if (text) values(on[0]).then(({ values: found }) => known.replaceChildren(...found.map((v) => h("option", { value: v.value }))), () => {});
    };
    const item = (m) => {
      const [way] = split(m), words = way !== m || !asks(m) ? summaryWords(m, right[on[0]], per()) : nameOfWay(m, right[on[0]], per()), pressed = all(m);
      return button([h("span", { "aria-hidden": "true" }, pressed ? "✓ " : ""), words], () => (asks(m) && way === m ? ask(m) : toggle(m)), "text", { "aria-pressed": asks(m) && way === m ? null : String(pressed) });
    };
    const chosen = (way) => [...new Set(on.flatMap((c) => measures[c] ?? []))].filter((m) => m !== way && split(m)[0] === way);
    const group = (title, list, more) => {
      const ways = list.filter((m) => can(m) && (!doubt(m) || on.some((c) => has(c, m))));
      return ways.length > 0 && h("div", { role: "group", "aria-label": title }, h("h4", null, title), more, h("div", { class: "ways" }, ways.flatMap((m) => [item(m), ...chosen(m).map(item)])));
    };
    /** Why a summary is not among those that fit. */
    const why = (m) => {
      const kinds = [...new Set(on.map((c) => right[c]))], holds = { number: "numbers", text: "text", date: "dates", "yes/no": "yes or no" };
      if (!on.some((c) => fits[c].includes(m))) return `${name} holds ${kinds.map((k) => holds[k] ?? k).join(" and ")}, and this needs ${NUMBERS.includes(m) || MORE.includes(m) || m === "slope" || m.startsWith("average") ? "numbers" : m === "days_between" ? "dates" : "labels"}.`;
      if (ASK_TIME.includes(m) && !timed) return "This needs the moment of each row. Choose the dates under “Which rows count”.";
      return OVER_TIME.includes(m) && !timed && !orders.length ? `${other} has no date and no number that says which row came first.` : doubt(m);
    };
    const kindOf = (list) => on.every((c) => list.includes(right[c]));
    function fill() {
      const text = finder.value.trim().toLowerCase(), code = on.every((c) => ["code", "id"].includes(info.what?.[c]));
      if (text) {
        const found = Object.keys(NAMES).filter((m) => `${nameOfWay(m, right[on[0]], per())} ${NAMES[m]} ${ALSO[m] ?? ""}`.toLowerCase().includes(text));
        return steady(body, () => body.replaceChildren(found.length ? h("ul", { class: "found" }, found.map((m) => h("li", null, can(m) ? item(m) : h("span", { class: "missing" }, nameOfWay(m, right[on[0]], per())), why(m) && h("small", null, why(m))))) : h("p", null, "No summary has this name. You can write it below.")));
      }
      const choose = !timed && orders.length > 1 && h("label", { class: "row" }, h("small", null, "The order comes from"), select(orders, by(), (v) => {
        order = v;
        if (Object.values(measures).flat().some((m) => OVER_TIME.includes(m))) send({ order: v });
        fill();
      }));
      const dates = kindOf(["date"]), labels = kindOf(["text", "yes/no"]) || code;
      return steady(body, () => body.replaceChildren(...[
        !dates && !labels && group("Fits this column", NUMBERS), labels && group("Labels", LABELS), dates && group("Dates", DATES),
        group(`Over time, by ${by()}`, OVER_TIME, choose), group("More", labels || dates ? MORE : [...MORE, "different", "most_common"]),
      ].filter(Boolean)));
    }
    fill();
    menu.replaceChildren(h("div", { class: "head" }, h("h3", null, `Add to ${name}`), button("×", () => menu.hidePopover(), "text", { "aria-label": "Close" })), finder, asking, body, ...(on.length === 1 ? [ownBox(on[0], writing)] : []));
    if (!menu.matches(":popover-open")) menu.showPopover();
    near();
    (writing ? menu.querySelector("textarea") : finder).focus();
    if (writing) menu.querySelector(".own-summary").scrollIntoView({ block: "nearest" });
  }

  // ---- a summary that somebody writes

  let draft = null; // what was typed and not added yet, so that closing the menu loses nothing
  function ownBox(column, writing) {
    if (!draft || draft.of !== writing?.name || writing) draft = { of: writing?.name, sql: writing?.sql ?? draft?.sql ?? "", name: writing?.name ?? draft?.name ?? "", saved: writing?.saved };
    const answer = h("div", { class: "formula-answer", role: "status" }), called = input(draft.name, { maxlength: 100, oninput: () => (draft.name = called.value) }), names = Object.keys(right).map((c) => [c, right[c], quoted(c, RESERVED)]), who = plural(5, one.startsWith("value of") ? "group" : one).replace(/^5 .*/, `5 ${one.startsWith("value of") ? "groups" : several}`);
    let wait, turn = 0, good = null;
    const ready = (found) => {
      good = found;
      add.disabled = tries.disabled = keep.disabled = !found;
    };
    const check = async (more = {}) => {
      const mine = ++turn, text = paper.text.trim();
      if (!text) return ready(null), answer.replaceChildren();
      try {
        const found = await app.act("try_own_summary", { text, of: info.tables[0], ...given(), ...more });
        if (mine !== turn) return undefined;
        if (found.wrong) {
          ready(null);
          paper.mark(found.at);
          return answer.replaceChildren(h("p", { class: "warn" }, found.wrong, " ", found.at?.instead && button(`Use ${found.at.instead}`, () => {
            const { from, to, instead } = found.at;
            paper.write(paper.text.slice(0, from) + instead + paper.text.slice(to), from + instead.length);
          }, "text")), found.each_row ? button("Make it a new column of the result…", () => {
            menu.hidePopover();
            equation(text);
          }, "text") : "");
        }
        ready(found);
        reads.set(called.value.trim(), found.reads);
        return answer.replaceChildren(h("p", null, `Gives ${{ number: "a number", text: "text", "yes/no": "yes or no", date: "a date" }[found.kind]} for ${one.startsWith("value of") ? "each group of rows" : `each ${one}'s rows`}.`), ...(found.groups ? [tried(found)] : []));
      } catch (error) {
        return mine === turn && (ready(null), answer.replaceChildren(problem(error)));
      }
    };
    /** A few results beside the rows that went in. */
    const tried = (found) => h("div", { class: "form" }, found.note && h("p", { class: "warn" }, found.note, " ", button("Show them", () => check({ groups: 5, blank: true }), "text")), found.all_rows && h("small", null, "These are over all rows. The table counts only those before each moment."),
      found.groups.length > 0 && table([{ key: "who", label: one.startsWith("value of") ? one.slice(9) : one }, { key: "value", label: "Result", num: found.kind === "number", render: (r) => (r.value == null ? h("span", { class: "missing" }, "blank") : typeof r.value === "number" ? num(r.value) : String(r.value)) },
        { key: "rows", label: `Rows that went in: ${found.columns.join(", ")}`, wrap: true, render: (r) => `${r.rows.map((x) => found.columns.map((c) => x[c] ?? "blank").join(", ")).join(" · ")}${r.count > r.rows.length ? ` · and ${num(r.count - r.rows.length)} more` : ""}` }], found.groups, { label: "Results for a few groups" }));
    const paper = pad({
      change(text) {
        draft.sql = text;
        such.hidden = Boolean(text.trim());
        clearTimeout(wait);
        turn++;
        wait = setTimeout(check, PAUSE);
      },
      run: () => good && done(),
      suggest: () => ({ columns: names, functions: Object.entries(FUNCTIONS).map(([f, gives]) => [f, gives, `${f}(x)`]) }),
      values: async () => ({ values: [] }),
    }, { label: "Your own summary in DuckDB SQL", rows: 2, language: { tokens, suggest } });
    paper.node.classList.add("short");
    const done = () => {
      const name = called.value.trim();
      if (!name) {
        called.focus();
        return tell("Give the summary a name. It names the new column.");
      }
      if (own.some((o) => o.name.toLowerCase() === name.toLowerCase() && o.name !== writing?.name)) return answer.replaceChildren(h("p", { class: "warn" }, `There is a summary called ${name} already. Choose another name.`));
      const made = { name, sql: paper.text.trim(), by: draft.saved ? "saved" : "person", ...(draft.saved && { saved: draft.saved }) };
      reads.set(name, good.reads);
      own = writing ? own.map((o) => (o.name === writing.name ? made : o)) : [...own, made];
      draft = null;
      menu.hidePopover();
      send();
      return tell(`${name} is added.`);
    };
    const add = button(writing ? "Change" : "Add", done, "", { disabled: true }), tries = button(`Try on ${who}`, () => check({ groups: 5 }), "text", { disabled: true });
    const all = () => savedDialog(app, "summary", { name: info.tables[0], keep: good && { given: () => ({ table: info.tables[0], sql: paper.text.trim() }) },
      fits: (s) => (s.missing?.length ? `${info.tables[0]} has no ${s.missing.join(", ")}.` : null), use: (s) => {
        draft = { of: undefined, sql: s.sql, name: s.name, saved: { name: s.name, version: s.version, checksum: s.checksum } };
        setTimeout(() => open([column], opener));
      } });
    const keep = button("Save for all projects…", all, "text", { disabled: true }), saved = button("Saved ones…", all, "text");
    const x = quoted(column, RESERVED), beside = columns.find((c) => c !== column && right[c] === "number" && !["code", "id"].includes(info.what?.[c])), y = beside && quoted(beside, RESERVED);
    const examples = right[column] === "number" ? [`max(${x}) - min(${x})`, `sum(${x}) / count(*)`, ...(y ? [`avg(${x} / nullif(${y}, 0))`, `avg(${x}) FILTER (WHERE ${y} > 0)`] : [])] : right[column] === "date" ? [`date_diff('day', min(${x}), max(${x}))`] : right[column] === "yes/no" ? [`count(*) FILTER (WHERE ${x})`] : [`count(DISTINCT ${x})`];
    const such = h("div", null, h("small", null, "Such as "), h("div", { class: "examples" }, examples.map((sql) => button(sql, () => paper.write(sql, sql.length), "text"))));
    such.hidden = Boolean(draft.sql);
    paper.set(draft.sql);
    if (draft.sql) check();
    return h("div", { class: "own-summary form" }, h("div", { class: "head" }, h("h4", null, "Your own"), h("small", null, "DuckDB SQL")), paper.node,
      such, answer, h("div", { class: "row" }, field("Name of the new column", called), add), h("div", { class: "row" }, tries, keep, saved));
  }

  some();
  draw();
  const node = section({ title: `How to summarize ${other}`, key: "How to summarize", brief }, null, cost, h("div", { class: "find-summaries" }, search, changing, button("Use suggestions", anew, "text"), few), several_,
    h("table", { class: "summaries", "aria-label": `How to summarize ${other}` }, h("thead", null, h("tr", null, h("th", null, h("span", { class: "unseen" }, "Tick")), h("th", { scope: "col" }, "Column"), h("th", { scope: "col" }, "What it is"), h("th", { scope: "col" }, "Summaries"))), rows), menu);
  return { node, change(name) {
    const mine = own.find((o) => o.name === name);
    goTo(node);
    if (mine) open([place(mine)], rows.querySelector("button"), mine);
  }, write({ name, sql }) { // one that is not among them, to go on with it
    draft = { of: undefined, name, sql };
    goTo(node);
    open([columns.find((c) => sql.includes(c)) ?? columns[0]], rows.querySelector("button"));
  } };
}
