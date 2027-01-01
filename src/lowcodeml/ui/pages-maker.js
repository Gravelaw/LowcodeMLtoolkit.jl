// The chart builder of Explore: choose columns and the chart that fits them stands beside, drawn anew at each change.
// Which kind fits, and what else the same columns can be, comes from the server (chartmaker.py).
import { aboutPart } from "./pages-about.js";
import { askNames } from "./pages-codes.js";
import { aged, button, checkbox, closer, dialog, empty, field, fold, form, h, input, isType, plural, problem, select, tell, tick, toast } from "./core.js";
import { columnPicker } from "./columns.js";
import { dropBorders, openBorders } from "./pages-borders.js";
import { kindField } from "./kind-tiles.js";
import { byWords, drawChart, HOW, whereField } from "./pages-charts.js";

const PERIODS = [["fit", "What fits the dates"], ["day", "Each day"], ["week", "Each week"], ["month", "Each month"], ["quarter", "Each quarter"], ["year", "Each year"], ["weekday", "Weekday, Monday to Sunday"], ["hour", "Hour of the day"]];
const MAPS = ["together", "groups", "matrix"]; // they compare many columns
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
  const how = select([["", "Every value"], ...Object.entries(HOW).filter(([key]) => key !== "rows")], "");
  const kind = kindField(app, (key) => use(key));
  const also = select([["", "Nothing"], ...columns.numbers.map((c) => [c, c])], ""), areaParts = select([["amount", "Amounts"], ["share", "Shares of 100%"]], "amount"), middle = input("", { placeholder: "Decided by the answers" }), week = select([["monday", "Monday"], ["sunday", "Sunday"]], "monday");
  const smoothing = select([["0.5", "Less, more detail"], ["1", "Usual"], ["2", "More"]], "1"), bars = input("", { type: "number", min: 1, max: 100, placeholder: "Decided by the data" }), height = select([["share", "Percent of each group"], ["rows", "Number of rows"]], "share");
  const shows = select([["range", "How sure the average is (95% range)"], ["spread", "How far the rows spread (SD)"]], "range"), method = select([["spearman", "Steady rise or fall (Spearman)"], ["pearson", "Straight line (Pearson)"], ["strength", "Any link, labels too (0 to 1)"]], "spearman");
  const order = select([["size", "The largest first"], ["name", "By name"]], "size"), groups = input("", { type: "number", min: 1, max: 30, placeholder: "30" }), [where, whereBox] = whereField(app), without = checkbox();
  const own = { pair: [], kind: "", summary: false, saved: null, notes: [], looks: {}, dots: null }; // what somebody chose; the rest is left to the rules
  const plain = (c) => !["id", "ignore", "weight"].includes(roles[c]) && (roles[c] || !/^U?SUBJID$|(^|_)id$/i.test(c));
  const lands = select([["", "The one added last"]], ""), namesIn = select([["", "What fits"]], ""), classes = select([["places", "As many places in each"], ["width", "Each equally wide"]], "places");
  /** The files with borders of this project, with the one that is wanted chosen. */
  const listBorders = async (wanted = lands.value) => {
    const there = await app.act("borders", {}).catch(() => []), gone = wanted && !there.some((b) => b.name === wanted);
    lands.replaceChildren(...[...(there.length ? [] : [["", "None yet"]]), ...there.map((b) => [b.name, `${b.name} (${plural(b.places, "place")})`]), ...(gone ? [[wanted, `${wanted} (deleted)`]] : [])].map(([value, words]) => h("option", { value }, words)));
    lands.value = wanted || (there.toSorted((a, b) => b.added.localeCompare(a.added))[0]?.name ?? "");
    dropLand.hidden = !there.length || gone;
  };
  const addLand = () => openBorders(app, async (added) => { namesIn.value = ""; await listBorders(added.name); redraw(); });
  const dropLand = button("Delete these", () => dropBorders(app, lands.value, async () => { namesIn.value = ""; await listBorders(""); redraw(); }), "text");
  /** What somebody notes on the chart stays with these choices. */
  const noted = (settings, notes) => {
    own.notes = notes;
    settings.notes = notes.length ? notes : undefined;
  };
  /** Colours and names of the groups, which stay with them too. */
  const dressed = (settings, looks) => {
    own.looks = looks;
    settings.options = { ...settings.options, legend: Object.keys(looks).length ? looks : undefined };
  };
  // Which two groups the dots of a dumbbell chart are. Until someone chooses, they are the two largest.
  const dots = [0, 1].map((k) => select([], "", () => {
    const pair = dots.map((box) => box.value);
    if (pair[0] === pair[1]) pair[1 - k] = own.pair[1 - k] === pair[k] ? own.pair[k] : own.pair[1 - k]; // they change places
    own.dots = { of: colour.value, pair };
  }));
  const dotsNow = () => (own.dots?.of === colour.value ? own.dots.pair : null);
  const ticks = h("div");
  let picked = null, offered = "", latest = 0, fitsFor = "", kindsThatFit = [];

  /** The list of columns that takes the place of Across and Up. What it offers depends on the kind. */
  const offer = (start = null) => {
    const labels = own.kind === "together" && method.value === "strength", state = `${own.kind} ${labels}`;
    if (offered === state && !start) return;
    offered = state;
    const options = labels ? columns.all : [...new Set([...columns.values, ...dates])];
    picked = columnChoice(options, options.filter((c) => (own.kind === "groups" ? columns.values.includes(c) : true) && plain(c)), start);
    ticks.replaceChildren(picked.box);
  };
  const isMap = () => MAPS.includes(own.kind);
  const number = (box) => (box.value ? Number(box.value) : null);
  const wanted = () => {
    if (isMap()) {
      const chosen = picked.chosen()?.filter((c) => own.kind === "together" || c !== across.value) ?? null;
      if (chosen && !chosen.length) throw new Error("Tick a column other than the one that makes the groups.");
      return { kind: own.kind, across: own.kind === "groups" ? across.value : null, columns: chosen, options: { method: method.value }, where: where() };
    }
    return {
      across: dates.includes(across.value) ? `${across.value}:${period.value}` : across.value, up: up.value || null, colour: colour.value || null, also: (up.value && also.value) || null, summary: (up.value && own.summary && how.value) || null,
      kind: own.kind || null, where: where(), notes: own.notes.length ? own.notes : null, options: { borders: lands.value || null, names_in: namesIn.value || null, classes: classes.value, smoothing: Number(smoothing.value), bars: number(bars), height: height.value, shows: shows.value, order: order.value, groups: number(groups), without_rows: without.checked || null, parts: areaParts.value, middle: middle.value.trim() || null, week: week.value, axes: axes.value, dots: dotsNow(), legend: Object.keys(own.looks).length ? own.looks : null }, panels: panels.value || null, loose: true,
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
    borders: h("div", { class: "form" }, field("Borders", lands), h("div", { class: "row" }, button("Add borders", addLand), dropLand)), names_in: field("Names to match", namesIn, "The column of the borders that fits most of your names or codes is chosen."), classes: field("Steps", classes),
    across: field("Across", across), period: field("By", period), up: field("Up", up), also: field("Size", also), summary: field("Summary", how), colour: field("Colour", colour), dot0: field("First dot", dots[0]), dot1: field("Second dot", dots[1], "Change colours and names under “Adjust”, below the chart."), panels: field("A chart for each", panels), axes: field("Axes", axes), kind: kind.node,
    smoothing: field("Smoothing", smoothing), bars: field("Number of bars", bars), height: field("Height", height), parts: field("Show", areaParts), middle: field("Answer in the middle", middle), week: field("A week begins on", week), shows: field("Lines show", shows), without: tick("Show categories without rows", without), order: field("Order", order), groups: field("Most groups", groups), method: field("Look for", method),
  };
  /** Only the fields that change this chart. */
  const fit = (now) => {
    const map = isMap(), labels = PAIRS.includes(now) || POINTS.includes(now);
    const seen = {
      across: !["together", "matrix"].includes(now), also: SECOND.includes(now) && !(now === "gaps" && colour.value), period: !map && now !== "calendar" && dates.includes(across.value), up: !map, summary: !map && Boolean(up.value), colour: !map && now !== "map", borders: now === "map", names_in: now === "map", classes: now === "map", panels: !map && (!now || IN_PANELS.includes(now)), axes: !map && Boolean(panels.value), smoothing: ["curve", "violin", "ridges"].includes(now), bars: now === "histogram", height: now === "histogram" && Boolean(colour.value),
      dot0: now === "gaps" && Boolean(colour.value), dot1: now === "gaps" && Boolean(colour.value), shows: now === "averages", order: ORDERED.includes(now), groups: ORDERED.includes(now), method: now === "together", parts: now === "area" && Boolean(colour.value), middle: now === "lean", week: now === "calendar",
    };
    for (const [key, on] of Object.entries(seen)) fields[key].hidden = !on;
    fields.also.querySelector("label, .label, span").textContent = now === "gaps" ? "Second number" : "Size";
    const other = colour.value || up.value, has = (box, value) => [...box.options].some((o) => o.value === value);
    swap.hidden = !labels || !other || (POINTS.includes(now) && Boolean(colour.value)) || !has(across, other) || !has(colour.value ? colour : up, across.value);
    ticks.hidden = !map;
  };
  const chosenColumns = () => JSON.stringify([across.value, up.value, colour.value]);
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
    if (answer.kind === "gaps" && colour.value) {
      own.pair = answer.result.ends.map((end) => end.slice(answer.result.split.length + 3));
      dots.forEach((box, k) => {
        box.replaceChildren(...answer.result.choices.map((name) => h("option", { value: name }, name)));
        box.value = own.pair[k];
      });
    }
    if (answer.kind === "map") {
      namesIn.replaceChildren(...answer.result.names.map((key) => h("option", { value: key }, key)));
      [lands.value, namesIn.value] = [settings.options.borders, settings.options.names_in];
    }
    // A chart of many columns says nothing about the ones chosen above, so what fitted them still holds. Labels can
    // be places: the borders for a map are asked for when it is chosen.
    if (!isMap()) [fitsFor, kindsThatFit] = [chosenColumns(), [...new Set([...Object.keys(answer.kinds), ...("lollipop" in answer.kinds ? ["map"] : [])])]];
    kind.show({ kind: answer.kind, best: answer.suggested, fits: [...(fitsFor === chosenColumns() ? kindsThatFit : []), ...MAPS] }).catch(() => {});
    fit(answer.kind);
    fields.without.hidden = !answer.result.absent && !without.checked;
  };
  let pending = null;
  const redraw = () => (pending = work());
  const work = async () => {
    const mine = ++latest, late = setTimeout(() => mine === latest && aged(holder, "Working on the new answer. This is the one before it."), 400);
    let shown, answer = null;
    try {
      if (isMap()) offer();
      answer = await app.act("chart", { table: name, ...wanted() });
      if (mine === latest) shown = [...drawChart({ ...app, noted, dressed }, name, answer), askNames(app, name, answer.unnamed, async () => { await app.reload(); redraw(); }), aboutPart(app, name, answer.settings)].filter(Boolean);
    } catch (error) {
      shown = [error.code === "borders_missing" ? empty("A map needs borders", h("p", null, "Add a file with the borders of your countries, regions or districts. The app ships none, because it can't know which ones you need."), button("Add borders", addLand, "main")) : problem(error)];
    }
    clearTimeout(late);
    if (mine !== latest) return;
    if (!answer && own.kind === "map") kind.show({ kind: "map", best: null, fits: [...new Set([...kindsThatFit, "map", ...MAPS])] }).catch(() => {});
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
  const use = async (key) => {
    // What fits columns that were changed a moment ago comes with their chart.
    for (let last = null; last !== pending;) await (last = pending);
    const { labels, numbers, values } = columns, fits = kind.fits(key) && (MAPS.includes(key) || fitsFor === chosenColumns()), isLabel = labels.includes(across.value) && !numbers.includes(across.value);
    own.kind = key;
    if (key === "map") { // averages and shares compare places, totals show where the rows are
      if (!isLabel && !drawn?.kinds.map) across.value = labels[0] ?? across.value;
      colour.value = "";
      if (!up.value) [up.value, own.summary] = [values.find((c) => plain(c) && c !== across.value) ?? "", false];
      await listBorders();
    } else if (!fits) {
      const other = (names, not) => names.find((c) => c !== not) ?? "";
      own.summary = false;
      if (["line", "calendar"].includes(key)) across.value = dates[0] ?? across.value;
      else if (["area", "slope"].includes(key)) [across.value, up.value, colour.value] = [dates[0] ?? across.value, "", colour.value || other(labels, across.value)];
      else if (["treemap", "lollipop", "pie", "donut"].includes(key)) [across.value, up.value, colour.value] = [isLabel ? across.value : labels[0], "", ""];
      else if (key === "groups" || (key === "bars" && !isLabel)) across.value = labels[0] ?? across.value;
      else if (PAIRS.includes(key)) [across.value, up.value, colour.value] = isLabel ? [across.value, "", other(labels, across.value)] : [labels[0], "", other(labels, labels[0])];
      else if (POINTS.includes(key)) [across.value, up.value, colour.value] = [numbers[0], other(numbers, numbers[0]), ""];
      else if (["histogram", "curve", "cumulative"].includes(key) || (!isLabel && key !== "averages")) [across.value, up.value, colour.value] = [numbers[0], "", ""];
      else if (key !== "together") [across.value, up.value, colour.value] = isLabel || dates.includes(across.value) ? [across.value, up.value || other(values, across.value), ""] : [labels[0], other(values, labels[0]), ""];
    }
    redraw();
  };
  how.addEventListener("change", () => (own.summary = true));
  for (const box of [across, lands]) box.addEventListener("change", () => (namesIn.value = "")); // other names, or none
  up.addEventListener("change", () => up.value || (own.summary = false));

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
    Object.assign(own, { notes: settings.notes ?? [], looks: options.legend ?? {}, dots: options.dots ? { of: settings.colour, pair: options.dots } : null, saved: one.id ? one : null, kind: settings.kind, summary: Boolean(settings.summary) });
    if (settings.across) [across.value, period.value] = dates.includes(base) ? [base, span] : [settings.across, "fit"];
    [up.value, colour.value, how.value, also.value, panels.value] = [settings.up ?? "", settings.colour ?? "", settings.summary ?? "", settings.also ?? "", settings.panels ?? ""];
    [areaParts.value, middle.value, week.value, axes.value] = [options.parts ?? "amount", options.middle ?? "", options.week ?? "monday", options.axes ?? "same"];
    without.checked = Boolean(options.without_rows);
    [smoothing.value, bars.value, height.value, shows.value, method.value, order.value, groups.value] = [String(options.smoothing ?? 1), options.bars ?? "", options.height ?? "share", options.shows ?? "range", options.method ?? "spearman", options.order ?? "size", options.groups ?? ""];
    if (settings.kind === "map") {
      own.lands = options.borders;
      if (options.names_in) namesIn.replaceChildren(h("option", { value: options.names_in }, options.names_in));
      [namesIn.value, classes.value] = [options.names_in ?? "", options.classes ?? "places"];
    }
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
    if (own.kind === "map") await listBorders(own.lands);
    await redraw();
  };
  fit("bars");
  save.disabled = true;
  begin();
  return h("div", { class: "form" }, board && h("p", null, piece ? "This changes a chart on the dashboard " : "This chart is for the dashboard ", h("b", null, board), "."),
    h("form", { onchange: redraw, onsubmit: (e) => { e.preventDefault(); redraw(); } }, fields.across, fields.period, fields.up, fields.also, fields.summary, fields.colour, fields.dot0, fields.dot1, swap, fields.panels, fields.axes, fields.kind, fields.borders, fields.names_in, fields.classes, fields.method, fields.shows,
      fold("Options", ticks, fields.smoothing, fields.bars, fields.height, fields.parts, fields.middle, fields.week, fields.order, fields.groups, whereBox), fields.without), place, h("div", { class: "actions" }, save), saved);
}
