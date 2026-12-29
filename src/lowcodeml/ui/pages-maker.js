// The chart builder of Explore: choose columns and the chart that fits them stands beside, drawn anew at each change.
// Which kind fits, and what else the same columns can be, comes from the server (chartmaker.py).
import { aboutPart } from "./pages-about.js";
import { askNames } from "./pages-codes.js";
import { aged, button, closer, dialog, field, fold, form, h, input, problem, select, tell, toast, isType } from "./core.js";
import { columnPicker } from "./columns.js";
import { byWords, drawChart, HOW, whereField } from "./pages-charts.js";

const PERIODS = [["fit", "What fits the dates"], ["day", "Each day"], ["week", "Each week"], ["month", "Each month"], ["quarter", "Each quarter"], ["year", "Each year"], ["weekday", "Weekday, Monday to Sunday"], ["hour", "Hour of the day"]];
const MAPS = [["together", "Columns that move together"], ["groups", "Groups compared on many columns"], ["matrix", "Every pair of numbers"]];
const PAIRS = ["beside", "stacked", "share", "heatmap", "lean"], POINTS = ["scatter", "trend", "smooth", "distance", "contours", "density", "hexagons", "bubbles"], SECOND = ["bubbles", "gaps"], ORDERED = ["bars", "beside", "stacked", "share", "box", "steps", "averages", "violin", "ridges", "strip", "swarm", "gaps", "lollipop", "lean"];
const IN_PANELS = ["line", "bars", "beside", "stacked", "share", "histogram", "curve", "cumulative", "box", "averages", "scatter", "trend", "smooth", "distance", "density", "hexagons", "contours"];

/** The columns of a clustermap. Until someone ticks a box, the choice is left to the server. */
function columnChoice(options, usual, start) {
  const box = columnPicker("Columns", options, start ?? usual);
  let touched = Boolean(start);
  box.addEventListener("change", () => (touched = true));
  const chosen = () => {
    if (touched && !box.chosen.length) throw new Error("Tick at least one column.");
    return touched ? box.chosen : null;
  };
  return { chosen, box };
}

export function makerForm({ app, name, columns, holder }) {
  const { types, roles } = app.view.tables[name], dates = columns.dates, spans = dates.map((d) => [d, d]);
  const parts = dates.flatMap((d) => [`${d}:weekday`, ...(isType(types[d], "date") ? [] : [`${d}:hour`])]).map((p) => [p, byWords(p)]);
  const rest = [...new Set([...columns.labels, ...columns.numbers, ...columns.all])].filter((c) => !dates.includes(c));
  const across = select([...spans, ...rest.map((c) => [c, c])], dates[0] ?? columns.labels[0] ?? rest[0]);
  const period = select(PERIODS, "fit"), up = select([["", "Number of rows"], ...columns.values.map((c) => [c, c])], ""), colour = select([["", "Nothing"], ...columns.labels.map((c) => [c, c]), ...parts], "");
  const panels = select([["", "Nothing, one chart"], ...columns.labels.map((c) => [c, c])], ""), axes = select([["same", "The same in every panel"], ["own", "Its own in every panel"]], "same");
  const how = select([["", "Every value"], ...Object.entries(HOW).filter(([key]) => key !== "rows")], ""), kind = select([["", "What fits the columns"]], "");
  const also = select([["", "Nothing"], ...columns.numbers.map((c) => [c, c])], ""), areaParts = select([["amount", "Amounts"], ["share", "Shares of 100%"]], "amount"), middle = input("", { placeholder: "Decided by the answers" }), week = select([["monday", "Monday"], ["sunday", "Sunday"]], "monday");
  const smoothing = select([["0.5", "Less, more detail"], ["1", "Usual"], ["2", "More"]], "1"), bars = input("", { type: "number", min: 1, max: 100, placeholder: "Decided by the data" }), height = select([["share", "Percent of each group"], ["rows", "Number of rows"]], "share");
  const shows = select([["range", "How sure the average is (95% range)"], ["spread", "How far the rows spread (SD)"]], "range"), method = select([["spearman", "Steady rise or fall (Spearman)"], ["pearson", "Straight line (Pearson)"], ["strength", "Any link, labels too (0 to 1)"]], "spearman");
  const order = select([["size", "The largest first"], ["name", "By name"]], "size"), groups = input("", { type: "number", min: 1, max: 30, placeholder: "30" }), [where, whereBox] = whereField(app);
  const own = { kind: "", summary: false, saved: null }; // what somebody chose; the rest is left to the rules
  const plain = (c) => !["id", "ignore", "weight"].includes(roles[c]) && (roles[c] || !/^U?SUBJID$|(^|_)id$/i.test(c));
  const ticks = h("div");
  let picked = null, offered = "", latest = 0;

  /** The list of columns that takes the place of Across and Up. What it offers depends on the kind. */
  const offer = (start = null) => {
    const labels = own.kind === "together" && method.value === "strength", state = `${own.kind} ${labels}`;
    if (offered === state && !start) return;
    offered = state;
    const options = labels ? columns.all : [...new Set([...columns.values, ...dates])];
    picked = columnChoice(options, options.filter((c) => (own.kind === "groups" ? columns.values.includes(c) : true) && plain(c)), start);
    ticks.replaceChildren(picked.box);
  };
  const isMap = () => MAPS.some(([map]) => map === own.kind);
  const number = (box) => (box.value ? Number(box.value) : null);
  const wanted = () => {
    if (isMap()) {
      const chosen = picked.chosen()?.filter((c) => own.kind === "together" || c !== across.value) ?? null;
      if (chosen && !chosen.length) throw new Error("Tick a column other than the one that makes the groups.");
      return { kind: own.kind, across: own.kind === "groups" ? across.value : null, columns: chosen, options: { method: method.value }, where: where() };
    }
    return {
      across: dates.includes(across.value) ? `${across.value}:${period.value}` : across.value, up: up.value || null, colour: colour.value || null, also: (up.value && also.value) || null, summary: (up.value && own.summary && how.value) || null,
      kind: own.kind || null, where: where(), options: { smoothing: Number(smoothing.value), bars: number(bars), height: height.value, shows: shows.value, order: order.value, groups: number(groups), parts: areaParts.value, middle: middle.value.trim() || null, week: week.value, axes: axes.value }, panels: panels.value || null, loose: true,
    };
  };
  const swap = button("Swap the two", () => {
    const other = colour.value ? colour : up, before = across.value;
    own.kind = kind.value; // the kind stays, or the two would be turned back
    across.value = other.value;
    other.value = before;
    redraw();
  }, "text", { title: "What is across changes places with the other column" });
  const fields = {
    across: field("Across", across), period: field("By", period), up: field("Up", up), also: field("Size", also), summary: field("Summary", how), colour: field("Colour", colour), panels: field("A chart for each", panels), axes: field("Axes", axes), kind: field("Kind of chart", kind),
    smoothing: field("Smoothing", smoothing), bars: field("Number of bars", bars), height: field("Height", height), parts: field("Show", areaParts), middle: field("Answer in the middle", middle), week: field("A week begins on", week), shows: field("Lines show", shows), order: field("Order", order), groups: field("Most groups", groups), method: field("Look for", method),
  };
  /** Only the fields that change this chart. */
  const fit = (now) => {
    const map = isMap(), labels = PAIRS.includes(now) || POINTS.includes(now);
    const seen = {
      across: !["together", "matrix"].includes(now), also: SECOND.includes(now) && !(now === "gaps" && colour.value), period: !map && now !== "calendar" && dates.includes(across.value), up: !map, summary: !map && Boolean(up.value), colour: !map, panels: !map && (!now || IN_PANELS.includes(now)), axes: !map && Boolean(panels.value), smoothing: ["curve", "violin", "ridges"].includes(now), bars: now === "histogram", height: now === "histogram" && Boolean(colour.value),
      shows: now === "averages", order: ORDERED.includes(now), groups: ORDERED.includes(now), method: now === "together", parts: now === "area" && Boolean(colour.value), middle: now === "lean", week: now === "calendar",
    };
    for (const [key, on] of Object.entries(seen)) fields[key].hidden = !on;
    fields.also.querySelector("label, .label, span").textContent = now === "gaps" ? "Second number" : "Size";
    const other = colour.value || up.value, has = (box, value) => [...box.options].some((o) => o.value === value);
    swap.hidden = !labels || !other || (POINTS.includes(now) && Boolean(colour.value)) || !has(across, other) || !has(colour.value ? colour : up, across.value);
    ticks.hidden = !map;
  };
  const say = (answer) => {
    const { settings } = answer, [, base, span] = settings.across?.match(/^(.*):(\w+)$/) ?? [];
    if (own.kind !== answer.kind) own.kind = ""; // the columns do not fit it any more
    if (!isMap()) {
      if (dates.includes(base)) [across.value, period.value] = [base, span];
      else across.value = settings.across;
      if (colour.value) colour.value = settings.colour ?? "";
      how.value = settings.summary ?? "";
      also.value = settings.also ?? "";
      panels.value = settings.panels ?? "";
    }
    const best = Object.entries(answer.kinds).map(([key, title]) => [key, key === answer.suggested ? `${title} (fits best)` : title]);
    kind.replaceChildren(...[...best, ...MAPS].map(([key, title]) => h("option", { value: key, selected: key === answer.kind }, title)));
    fit(answer.kind);
  };
  const redraw = async () => {
    const mine = ++latest, late = setTimeout(() => mine === latest && aged(holder, "Working on the new answer. This is the one before it."), 400);
    let shown, answer = null;
    try {
      if (isMap()) offer();
      answer = await app.act("chart", { table: name, ...wanted() });
      if (mine === latest) shown = [...drawChart(app, name, answer), askNames(app, name, answer.unnamed, async () => { await app.reload(); redraw(); }), aboutPart(app, name, answer.settings)].filter(Boolean);
    } catch (error) {
      shown = [problem(error)];
    }
    clearTimeout(late);
    if (mine !== latest) return;
    if (answer) say(answer);
    else fit(own.kind || kind.value);
    drawn = answer;
    save.disabled = !answer;
    aged(holder);
    holder.replaceChildren(...shown);
    // The first chart comes with the page. Later ones are read out, and the focus stays where it is.
    if (mine > 1) tell([holder.querySelector(".notice p, h2").textContent, answer?.result.sentence].filter(Boolean).join(". "));
  };
  let drawn = null;

  /** Another kind. Where the columns do not fit it, the first ones that do are filled in. */
  const use = (key) => {
    const { labels, numbers, values } = columns, fits = [...kind.options].some((o) => o.value === key), isLabel = labels.includes(across.value) && !numbers.includes(across.value);
    own.kind = key;
    if (!fits) {
      const other = (names, not) => names.find((c) => c !== not) ?? "";
      own.summary = false;
      if (["line", "calendar"].includes(key)) across.value = dates[0] ?? across.value;
      else if (["area", "slope"].includes(key)) [across.value, up.value, colour.value] = [dates[0] ?? across.value, "", colour.value || other(labels, across.value)];
      else if (["treemap", "lollipop"].includes(key)) [across.value, up.value, colour.value] = [isLabel ? across.value : labels[0], "", ""];
      else if (key === "groups" || (key === "bars" && !isLabel)) across.value = labels[0] ?? across.value;
      else if (PAIRS.includes(key)) [across.value, up.value, colour.value] = isLabel ? [across.value, "", other(labels, across.value)] : [labels[0], "", other(labels, labels[0])];
      else if (POINTS.includes(key)) [across.value, up.value, colour.value] = [numbers[0], other(numbers, numbers[0]), ""];
      else if (["histogram", "curve", "cumulative"].includes(key) || (!isLabel && key !== "averages")) [across.value, up.value, colour.value] = [numbers[0], "", ""];
      else if (key !== "together") [across.value, up.value, colour.value] = isLabel || dates.includes(across.value) ? [across.value, up.value || other(values, across.value), ""] : [labels[0], other(values, labels[0]), ""];
    }
    redraw();
  };
  kind.addEventListener("change", (e) => {
    e.stopPropagation();
    use(kind.value);
  });
  how.addEventListener("change", () => (own.summary = true));
  up.addEventListener("change", () => up.value || (own.summary = false));

  // ---- by the name another program gives it
  const found = h("ul", { class: "files" }), search = input("", { type: "search", placeholder: "boxenplot, px.strip, heatmap", oninput: () => find(), onchange: (e) => e.stopPropagation(), onkeydown: (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    found.querySelector("button")?.click();
  } });
  let asked = 0;
  const find = async () => {
    const mine = ++asked, hits = search.value.trim() ? await app.act("find_kind", { text: search.value }).catch(() => []) : null;
    if (mine !== asked) return;
    found.replaceChildren(...(hits ?? []).map((one) => h("li", null, button(one.title, () => use(one.kind)), h("small", null, one.why))));
    if (hits && !hits.length) found.replaceChildren(h("li", null, "No chart goes by this name."));
  };

  // ---- saved charts
  const list = h("ul", { class: "files" }), save = button("Save this chart", () => {
    const title = input(own.saved?.name ?? "", { required: true, maxlength: 80 }), answer = drawn;
    const { close } = dialog("Save this chart", form("Save", async () => {
      const again = own.saved && own.saved.name.toLowerCase() === title.value.trim().toLowerCase();
      own.saved = await app.act("save_chart", { name: title.value, table: name, settings: answer.settings, id: again ? own.saved.id : null });
      close();
      toast("Saved. It is under “Saved charts”.");
      await listSaved();
    }, field("Name", title, own.saved ? "With the same name it takes the place of the saved one." : "It keeps your choices, not the numbers, so it always shows the table as it is.")), [closer("Cancel")]);
  });
  const saved = fold("Saved charts", list);
  const listSaved = async () => {
    const { charts } = await app.act("saved_charts", {});
    saved.hidden = !charts.length;
    saved.querySelector("summary").textContent = `Saved charts (${charts.length})`;
    list.replaceChildren(...charts.map((one) => {
      const line = h("li", null, one.table_gone ? h("span", null, one.name) : h("a", { href: app.address("explore", { table: one.table, chart: one.id }), "aria-current": one.id === own.saved?.id ? "true" : null }, one.name), h("small", null, one.table_gone ? `Its table ${one.table} is gone.` : one.table !== name && `Table ${one.table}`),
        button("Delete", async () => {
          await app.act("delete_chart", { chart: one.id });
          line.replaceChildren(h("span", null, `${one.name} is deleted.`), !one.table_gone && button("Put it back", async () => {
            await app.act("save_chart", { name: one.name, table: one.table, settings: one.settings });
            await listSaved();
          }, "text"));
        }, "text", { "aria-label": `Delete ${one.name}` }));
      return line;
    }));
    return charts;
  };
  const fill = ({ settings, ...one }) => {
    const { options = {} } = settings, [, base, span] = settings.across?.match(/^(.*):(\w+)$/) ?? [];
    Object.assign(own, { saved: one.id ? one : null, kind: settings.kind, summary: Boolean(settings.summary) });
    if (settings.across) [across.value, period.value] = dates.includes(base) ? [base, span] : [settings.across, "fit"];
    [up.value, colour.value, how.value, also.value, panels.value] = [settings.up ?? "", settings.colour ?? "", settings.summary ?? "", settings.also ?? "", settings.panels ?? ""];
    [areaParts.value, middle.value, week.value, axes.value] = [options.parts ?? "amount", options.middle ?? "", options.week ?? "monday", options.axes ?? "same"];
    [smoothing.value, bars.value, height.value, shows.value, method.value, order.value, groups.value] = [String(options.smoothing ?? 1), options.bars ?? "", options.height ?? "share", options.shows ?? "range", options.method ?? "spearman", options.order ?? "size", options.groups ?? ""];
    whereBox.querySelector("input").value = settings.where ?? "";
    if (isMap()) offer(settings.columns ?? null);
  };
  // ---- a chart for a dashboard, new or one that is changed
  const { board, piece } = app.query, back = () => app.go("explore", { view: "dashboards", board });
  const place = board && h("div", { class: "actions" }, button("Cancel", back), button(piece ? "Update on the dashboard" : "Add to this dashboard", async () => {
    if (!drawn) return;
    const { settings } = drawn;
    if (piece) {
      const { charts, revision } = await app.act("saved_dashboard", { name: board });
      await app.act("save_dashboard", { name: board, revision, charts: charts.map((c) => (c.id === piece ? { ...c, table: name, settings } : c)) });
    } else await app.act("add_to_dashboard", { name: board, table: name, settings });
    back();
  }, "main"));
  const begin = async () => {
    const charts = await listSaved().catch(() => []), one = charts.find((c) => c.id === app.query.chart && c.table === name);
    if (one) fill(one);
    if (piece) {
      const { charts: placed } = await app.act("saved_dashboard", { name: board }).catch(() => ({ charts: [] })), old = placed.find((c) => c.id === piece);
      if (old?.table === name) fill({ settings: old.settings });
    }
    // A link from the overview names what to draw.
    const { kind: called, across: there, up: high, also: second, colour: tone, panels: each, summary } = app.query, known = (box, c) => [...box.options].some((o) => o.value === c);
    if (!one && !piece && there && known(across, there.replace(/:\w+$/, ""))) fill({ settings: { kind: called ?? "", across: there, up: high && known(up, high) ? high : "", also: second && known(also, second) ? second : "", colour: tone && known(colour, tone) ? tone : "", panels: each && known(panels, each) ? each : "", summary: summary ?? "" } });
    else if (!one && !piece && called) return use(called);
    await redraw();
  };
  fit("bars");
  save.disabled = true;
  begin();
  return h("div", { class: "form" }, board && h("p", null, piece ? "This changes a chart on the dashboard " : "This chart is for the dashboard ", h("b", null, board), "."),
    h("form", { onchange: redraw, onsubmit: (e) => { e.preventDefault(); redraw(); } }, fields.across, fields.period, fields.up, fields.also, fields.summary, fields.colour, swap, fields.panels, fields.axes, fields.kind, fields.method, fields.shows,
      fold("Options", ticks, fields.smoothing, fields.bars, fields.height, fields.parts, fields.middle, fields.week, fields.order, fields.groups, whereBox)),
    fold("Find a kind of chart", field("Name", search, "Names from Plotly, Seaborn and Altair work too."), found), place, h("div", { class: "actions" }, save), saved);
}
