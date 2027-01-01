// Dashboards: up to eight charts on one page that share filters. A value that is kept
// on a chart has a button that sets a filter.
// The server keeps the choices and draws every chart from its table as it is now (dashboards.py).
import { beneath, blob, button, checkbox, closer, dialog, empty, facts, field, form, h, input, more, notice, plural, problem, save, section, select, tell, tick, toast, isType } from "./core.js";
import { drawChart, HOW } from "./pages-charts.js";
import { whatItHolds } from "./pages-report.js";

export const boardTabs = (app, now) => {
  const { table } = app.query, to = (query, words, current) => h("a", { href: app.address("explore", query), "aria-current": current ? "page" : null }, words);
  return h("nav", { class: "tabs of-page", "aria-label": "Show" }, to({ table }, "Questions", now === "questions"), to({ view: "dashboards" }, "Dashboards", now === "dashboards"));
};

/** Asks for a name and makes what `act` does with it. */
function named(title, word, before, act) {
  const name = input(before, { required: true, maxlength: 80 });
  const { close } = dialog(title, form(word, async () => {
    await act(name.value.trim());
    close();
  }, field("Name", name)), [closer("Cancel")]);
}

/** Choose what a tile with one number shows. `act` gets the table and the settings. */
function numberForm(app, start, act) {
  const names = Object.keys(app.view.tables), name = select(names, start?.table ?? names[0]), rest = h("div", { class: "form" });
  let settings;
  const fill = (old) => {
    const { types } = app.view.tables[name.value], of = (...families) => Object.keys(types).filter((c) => isType(types[c], ...families));
    const [day, period] = old.across?.split(/:(?=[a-z]+$)/) ?? [""];
    const up = select([["", "Number of rows"], ...of("whole", "decimal", "yes or no")], old.up ?? ""), how = select(Object.entries(HOW).filter(([key]) => key !== "rows"), old.summary ?? "mean");
    const date = select([["", "All rows together"], ...of("date", "moment")], day), each = select([["day", "Day"], ["week", "Week"], ["month", "Month"], ["quarter", "Quarter"], ["year", "Year"]], period ?? "month");
    const parts = [field("Number", up), field("Summary", how), field("Compare over", date), field("Period", each, "The last complete one stands beside the one before it.")];
    const fit = () => {
      parts[1].hidden = !up.value;
      parts[3].hidden = !date.value;
    };
    up.addEventListener("change", fit);
    date.addEventListener("change", fit);
    fit();
    rest.replaceChildren(...parts);
    settings = () => ({ kind: "number", up: up.value || null, summary: up.value ? how.value : null, across: date.value ? `${date.value}:${each.value}` : null, where: old.where ?? null });
  };
  name.addEventListener("change", () => fill(usual()));
  const usual = () => {
    const { types } = app.view.tables[name.value], day = Object.keys(types).find((c) => isType(types[c], "date", "moment"));
    return day ? { across: `${day}:month` } : {};
  };
  fill(start?.settings ?? usual());
  const { close } = dialog("One number", form(start ? "Save" : "Add", async () => {
    await act(name.value, settings());
    close();
  }, field("Table", name), rest), [closer("Cancel")]);
}

/** A tile with one number: large, with the sentence that says what it is. */
const numberTile = (own, table, r, settings) => {
  const keep = () => own.keep({ title: r.name, table, text: r.sentence, scope: r.scope.note, notes: [r.doubt, ...r.notes].filter(Boolean), chart: settings });
  const box = h("div", { class: "form" }, h("p", { class: "big" }, r.text), h("p", null, r.sentence), r.before != null && facts([[r.period, r.text], [r.period_before, r.text_before]]),
    h("p", null, h("small", null, [`${r.scope.note[0].toUpperCase()}${r.scope.note.slice(1)}.`, ...r.notes].join(" "))), r.doubt && notice("warn", r.doubt));
  box.keep = keep;
  box.classList.add("keeps");
  return [section(r.name, null, box)];
};
const drawing = (own, { table, drawn }) => (drawn.kind === "number" ? numberTile(own, table, drawn.result, drawn.settings) : drawChart(own, table, drawn));

/** Puts a chart on a dashboard that is there, or on a new one. */
export async function toBoard(app, table, settings) {
  const boards = await app.act("dashboards", {}), latest = [...boards].sort((a, b) => b.saved.localeCompare(a.saved))[0];
  const which = select([...boards.map((b) => [b.name, `${b.name} (${plural(b.charts, "chart")})`]), ["", "A new dashboard"]], latest?.name ?? ""), name = input("", { maxlength: 80 }), fresh = field("Name of the new dashboard", name);
  const fit = () => {
    fresh.hidden = Boolean(which.value);
    name.required = !which.value;
  };
  which.addEventListener("change", fit);
  fit();
  const { close } = dialog("Add to dashboard", form("Add", async () => {
    const board = which.value || name.value.trim();
    await app.act("add_to_dashboard", { name: board, table, settings });
    close();
    toast(`Added to ${board}.`, false, app.address("explore", { view: "dashboards", board }));
  }, boards.length > 0 && field("Dashboard", which), fresh), [closer("Cancel")]);
}

export async function boardsPage(app, page) {
  const boards = await app.act("dashboards", {}), { board } = app.query;
  const open = (name) => app.go("explore", { view: "dashboards", board: name });
  const make = () => named("New dashboard", "Make it", "", async (name) => {
    if (boards.some((b) => b.name.toLowerCase() === name.toLowerCase())) throw new Error(`There is a dashboard named ${name} already.`);
    await app.act("save_dashboard", { name, charts: [] });
    open(name);
  });
  const tabs = boardTabs(app, "dashboards"), about = "Several charts side by side that answer to the same filters, always from the tables as they are now.";
  if (!boards.length) return { ...page, about, body: [tabs, empty("No dashboard yet", h("p", null, "Make one here, or press “Add to dashboard” under a chart."), button("New dashboard", make, "main"))] };
  const shown = boards.find((b) => b.name === board) ?? [...boards].sort((a, b) => b.saved.localeCompare(a.saved))[0];
  const { node, tools, addNumber } = boardOf(app, shown.name);
  return {
    ...page, about,
    actions: [
      boards.length > 1 && h("label", { class: "beside" }, h("span", null, "Dashboard"), select(boards.map((b) => b.name), shown.name, open)),
      button("Add a chart", () => app.go("explore", { board: shown.name })), button("Add a number", addNumber), ...more(...tools, button("New dashboard", make)),
    ],
    body: [tabs, node],
  };
}

const titleOf = ({ table, settings: s }) => `${s.up && s.summary ? `${HOW[s.summary]} of ${s.up}` : s.up ?? "Rows"}${s.across ? ` by ${s.across}` : ""} (${table})`;

function boardOf(app, name) {
  const grid = h("div", { class: "dashboard" }), bar = h("div", { class: "row filters" }), counted = h("p", { role: "status" }), node = h("div", { class: "says" }, h("h2", null, name), bar, counted, grid);
  const sizes = new Map(); // what draws the charts of each tile anew
  let state = null, filters = [], turn = 0, saving = Promise.resolve();
  const plain = (all) => all.map(({ column, values, from, to }) => ({ column, values, from, to }));

  /** Saves one after the other, each with the revision that the one before it gave. */
  const keep = (change) => (saving = saving.then(async () => {
    const { revision } = await app.act("save_dashboard", { name, ...change, revision: state.revision });
    state.revision = revision;
  }).catch((error) => toast(error.message, true)));
  const keepCharts = () => keep({ charts: state.charts.map(({ id, table, settings, width }) => ({ id, table, settings, width })) });

  // The charts of this page answer to the filters. Everything else about them is as on "Make a chart".
  const own = Object.create(app);
  own.board = null;
  own.noted = (settings, notes) => {
    const one = state.charts.find((c) => c.drawn?.settings === settings);
    one.settings = { ...one.settings, notes: notes.length ? notes : undefined };
    keepCharts();
  };
  own.dressed = (settings, looks) => {
    const one = state.charts.find((c) => c.drawn?.settings === settings);
    one.settings = { ...one.settings, options: { ...one.settings.options, legend: Object.keys(looks).length ? looks : undefined } };
    keepCharts();
  };
  const choose = (pick) => {
    for (const [column, value] of Object.entries(pick)) {
      const old = filters.find((f) => f.column === column);
      if (old) Object.assign(old, { values: [value], from: null, to: null });
      else if (filters.length < 5) filters.push({ column, values: [value] });
      else return toast("A dashboard has at most five filters. Remove one first.", true);
    }
    apply();
  };
  const apply = () => {
    keep({ filters: plain(filters) });
    return load();
  };

  async function load(again) {
    const mine = ++turn, late = setTimeout(() => mine === turn && grid.classList.add("aged"), 400), focus = [...grid.children].findIndex((c) => c.contains(document.activeElement));
    let next;
    try {
      next = await app.act("dashboard", { name, filters: state ? plain(filters) : null, again });
    } catch (error) {
      if (mine === turn) grid.replaceChildren(problem(error));
      return;
    } finally {
      clearTimeout(late);
      if (mine === turn) grid.classList.remove("aged");
    }
    if (mine !== turn) return;
    next.revision = Math.max(next.revision, state?.revision ?? 0);
    const first = !state;
    state = next;
    filters = next.filters.map((f) => ({ ...f }));
    drawFilters();
    drawCharts();
    if (focus >= 0) grid.children[focus]?.querySelector(".stage-plot")?.focus({ preventScroll: true });
    if (!first) tell(counted.textContent);
  }

  // ---- filters

  const isSet = (f) => f.values?.length > 0 || f.from != null || f.to != null;
  const saidOf = (f) => (f.values?.length ? (f.values.length > 2 ? `${f.values.length} chosen` : f.values.join(", ")) : isSet(f) ? [f.from != null && `from ${f.from}`, f.to != null && `to ${f.to}`].filter(Boolean).join(" ") : "all");

  /** One filter: a button that says what is chosen, and its sheet. It stays in the page while the charts are drawn
   * again, so the sheet stays open and the focus where it is. */
  function filterOf(column) {
    const now = () => filters.find((f) => f.column === column), words = h("span"), body = h("div", { class: "form" });
    const sheet = h("div", { class: "menu filter-sheet", popover: "auto" }, body);
    const opener = button([h("span", null, h("b", null, column), ": ", words), h("span", { class: "arrow", "aria-hidden": "true" })], () => {
      sheet.togglePopover();
      beneath(sheet, opener);
    }, "", { "aria-haspopup": "dialog" });
    sheet.setAttribute("role", "group");
    sheet.setAttribute("aria-label", `Filter on ${column}`);
    const change = (values) => {
      Object.assign(now(), values);
      apply();
    };
    const remove = button("Remove", () => {
      sheet.hidePopover();
      filters = filters.filter((f) => f.column !== column);
      apply();
      bar.querySelector("select, button")?.focus();
    }, "text", { "aria-label": `Remove the filter on ${column}` });
    let fill;
    const build = (f) => {
      if (!f.kind) {
        body.replaceChildren(h("p", null, `No table on this dashboard has the column ${column}.`), remove);
        return () => {};
      }
      if (f.kind !== "label") {
        const type = f.kind === "date" ? { type: "date", min: f.lowest, max: f.highest } : { type: "number", step: "any" };
        const end = (key, usual) => input(f[key] ?? "", { ...type, placeholder: usual, onchange: (e) => change({ [key]: e.target.value === "" ? null : e.target.value, values: [] }) });
        const from = end("from", f.lowest), to = end("to", f.highest);
        body.replaceChildren(field("From", from), field("To", to), remove);
        return (next) => {
          from.value = next.from ?? "";
          to.value = next.to ?? "";
        };
      }
      const list = h("div", { class: "form" }), listed = f.choices.map((c) => c.name);
      let asked = 0;
      const offer = (choices) => {
        const boxes = choices.map(({ name: value, rows }) => tick(h("span", null, value, rows != null && [" ", h("small", null, plural(rows, "row"))]), checkbox(now()?.values?.includes(value) ?? false, { value, onchange: (e) => change({ values: (now().values ?? []).filter((v) => v !== value).concat(e.target.checked ? value : []), from: null, to: null }) })));
        list.replaceChildren(...(boxes.length ? boxes : [h("p", null, "Nothing found.")]));
      };
      const search = input("", { type: "search", placeholder: "Search", "aria-label": `Search the values of ${column}`, oninput: async () => {
        const mine = ++asked, text = search.value.trim();
        const found = !text ? f.choices : f.more ? await app.act("filter_values", { name, column, search: text }) : f.choices.filter((c) => c.name.toLowerCase().includes(text.toLowerCase()));
        if (mine === asked) offer(found);
      } });
      body.replaceChildren(...[(f.more > 0 || f.choices.length > 12) && search, list, f.more > 0 && h("small", null, `The ${f.choices.length} most common are listed. Search for the others.`), remove].filter(Boolean));
      return (next) => {
        if (sheet.matches(":popover-open") && list.childElementCount) return list.querySelectorAll("input").forEach((box) => (box.checked = next.values?.includes(box.value) ?? false));
        search.value = "";
        offer([...(next.values ?? []).filter((v) => !listed.includes(v)).map((v) => ({ name: v })), ...f.choices]);
      };
    };
    return { node: h("div", { class: "filter" }, opener, sheet), opener, update: (f) => {
      words.textContent = saidOf(f);
      fill ??= build(f);
      fill(f);
    } };
  }
  const chips = new Map(), after = h("div", { class: "row" });
  bar.append(after);

  function drawFilters() {
    for (const [column, { node }] of chips) {
      if (filters.some((f) => f.column === column)) continue;
      node.remove();
      chips.delete(column);
    }
    for (const f of filters) {
      if (!chips.has(f.column)) {
        chips.set(f.column, filterOf(f.column));
        after.before(chips.get(f.column).node);
      }
      chips.get(f.column).update(f);
    }
    const free = state.columns.filter((c) => !filters.some((f) => f.column === c));
    const add = filters.length < 5 && free.length > 0 && select([["", "Add a filter"], ...free], "", (column) => {
      if (!column) return;
      filters.push({ column });
      apply().then(() => {
        chips.get(column)?.opener.focus();
        chips.get(column)?.opener.click();
      });
    }, { "aria-label": "Add a filter" });
    after.replaceChildren(...[add, filters.some(isSet) && button("Clear", clear, "text", { title: "Show all rows again" })].filter(Boolean));
    bar.hidden = !state.charts.length;
    counted.textContent = state.rows.join(". ");
  }

  // ---- charts

  const clear = () => {
    for (const f of filters) Object.assign(f, { values: [], from: null, to: null });
    return apply();
  };
  function move(i, by) {
    const to = i + by, all = state.charts;
    if (to < 0 || to >= all.length) return;
    [all[i], all[to]] = [all[to], all[i]];
    keepCharts();
    const parts = [...grid.children];
    by < 0 ? parts[to].before(parts[i]) : parts[to].after(parts[i]);
    [...grid.children].forEach((part, k) => part.controls(k));
    settle();
    grid.children[to].querySelector(".tile-menu > button").focus();
    tell(`Place ${to + 1} of ${all.length}.`);
  }
  const change = async (act) => {
    act();
    await keepCharts();
    return load();
  };
  /** The tiles that stand in the same row as this one: halves in pairs, a full one alone. */
  const besides = (one) => {
    const rows = [];
    for (const next of state.charts) {
      const last = rows.at(-1);
      last?.length === 1 && last[0].width !== "full" && next.width !== "full" ? last.push(next) : rows.push([next]);
    }
    return rows.find((row) => row.includes(one)) ?? [one];
  };
  /** After tiles moved or changed their width, each has the height of the row where it stands now. */
  const settle = () => sizes.forEach((charts) => charts.forEach((draw) => draw()));
  function drawCharts() {
    sizes.clear();
    if (!state.charts.length) return grid.replaceChildren(empty("This dashboard is empty", h("p", null, "Add up to eight charts. Each one keeps following its table."), button("Add a chart", () => app.go("explore", { board: name }), "main")));
    grid.replaceChildren(...state.charts.map((one, k) => {
      const where = { table: one.table, board: name, piece: one.id }, menu = h("div", { class: "row tile-menu" }), number = one.settings.kind === "number";
      const edit = () => (number ? numberForm(app, one, async (table, settings) => {
        await change(() => Object.assign(one, { table, settings }));
      }) : app.go("explore", where));
      let shown;
      if (one.gone) shown = [section(titleOf(one), null, h("p", null, one.gone), one.missing && h("div", { class: "row" }, button("Choose another column", edit)))];
      else if (one.problem) shown = [section(titleOf(one), null, h("p", null, one.problem), one.empty && h("div", { class: "row" }, button("Clear the filters", clear)))];
      else {
        sizes.set(one, new Set());
        const mine = Object.create(own), row = { name: () => `row of ${besides(one)[0].id}`, charts: sizes.get(one), resize: () => besides(one).forEach((tile) => sizes.get(tile)?.forEach((draw) => draw())) };
        mine.choose = Object.assign((pick) => choose(pick), { row });
        shown = drawing(mine, one);
      }
      const [frame] = shown, part = h("div", { class: `part ${one.width}` }, shown);
      const above = [
        one.before && notice("warn", one.before, button("Update", () => load([one.id]))),
        one.behind && notice("warn", `${one.table} is out of date: ${one.behind.join(", ")} changed after it was made. `, h("a", { href: app.address("data", { table: one.table }) }, "Update it")),
        one.not_filtered?.length > 0 && h("p", null, h("small", null, `Not filtered by ${one.not_filtered.join(", ")}.`)), one.very_few && h("p", { class: "warn" }, `Only ${plural(one.rows, "row")}: very few rows, so these figures say little.`)].filter(Boolean);
      frame.querySelector("header").after(...above);
      // The head has one button. What a chart brings along, such as a link to a test, goes into its menu.
      const head = frame.querySelector("header > .tools"), brought = [...head.children], box = frame.querySelector(".chart-box, .keeps");
      frame.querySelector("header > .folder")?.remove();
      head.replaceChildren(menu);
      part.controls = (i) => {
        const at = () => state.charts.indexOf(one);
        const [opener, list] = more(
          button("Edit", edit), ...brought, box && button("Add to report", () => box.keep()), i > 0 && button("Up", () => move(at(), -1)), i < state.charts.length - 1 && button("Down", () => move(at(), 1)),
          button(one.width === "full" ? "Half width" : "Full width", () => {
            one.width = one.width === "full" ? "half" : "full";
            part.className = `part ${one.width}`;
            keepCharts();
            settle();
            part.controls(at());
            menu.querySelector("button").focus();
          }),
          button("Copy", () => (state.charts.length >= 8 ? toast("A dashboard has at most eight charts. Start a second dashboard.", true) : change(() => state.charts.splice(at() + 1, 0, { ...one, id: null })))),
          button("Remove", () => {
            const place = at();
            change(() => state.charts.splice(place, 1));
            toast("Removed from the dashboard.", false, { words: "Undo", act: () => change(() => state.charts.splice(place, 0, one)) });
          }));
        opener.setAttribute("aria-label", `More for chart ${i + 1}, ${frame.querySelector("h2").textContent}`);
        menu.replaceChildren(opener, list);
      };
      part.controls(k);
      return part;
    }));
  }

  // ---- the whole of it

  const findings = () => {
    const out = [], collect = Object.create(own);
    collect.keep = (finding) => out.push(finding);
    for (const one of state.charts.filter((c) => c.drawn)) {
      const nodes = drawing(collect, one);
      nodes.flatMap((n) => [...n.querySelectorAll(".chart-box, .keeps")]).forEach((box) => box.keep());
    }
    return out;
  };
  const filterWords = () => {
    const said = filters.filter((f) => f.values?.length || f.from != null || f.to != null).map((f) => `${f.column}: ${f.values?.length ? f.values.join(", ") : [f.from != null && `from ${f.from}`, f.to != null && `to ${f.to}`].filter(Boolean).join(" ")}`);
    return said.length ? `Filtered by ${said.join("; ")}.` : "All rows, without a filter.";
  };
  const tools = [
    button("Save as a page", async () => {
      const kept = findings();
      if (!kept.length) return toast("There is no chart to save yet.", true);
      const words = `${filterWords()} ${state.rows.join(". ")}.\nThis file holds the pictures and the numbers behind them, up to 1,000 lines per chart. Filters do not work in this file, and it does not follow the tables any more.`;
      // Each result gets its place as a name, so that the choice beside it finds it again.
      const sent = kept.map(({ from, total, ...finding }, i) => ({ ...finding, id: String(i) }));
      await whatItHolds(app, `${name.replace(/[^\w -]+/g, "").trim() || "dashboard"}.html`, { of: sent, write: (choice) => blob(`${app.home()}/report.html`, { title: name, summary: words, findings: sent, choice }) });
    }),
    button("Add all to the report", async () => {
      const kept = findings();
      for (const finding of kept) await app.keep({ ...finding, notes: [...(finding.notes ?? []), `From the dashboard ${name}. ${filterWords()}`] }, true);
      toast(`${plural(kept.length, "chart")} added to the report.`, false, app.address("report"));
    }),
    button("Copy this dashboard", () => named("Copy this dashboard", "Copy", `${name} (copy)`, async (next) => {
      await saving;
      await app.act("copy_dashboard", { name, new: next });
      app.go("explore", { view: "dashboards", board: next });
    })),
    button("Rename", () => named("Rename this dashboard", "Rename", name, async (next) => {
      await saving;
      await app.act("rename_dashboard", { name, new: next });
      app.go("explore", { view: "dashboards", board: next });
    })),
    button("Delete", async () => {
      await saving;
      const { was } = await app.act("delete_dashboard", { name });
      toast(`${name} is deleted.`, false, { words: "Undo", act: async () => {
        await app.act("save_dashboard", { name: was.name, charts: was.charts, filters: was.filters });
        app.go("explore", { view: "dashboards", board: name });
        app.reload();
      } });
      app.go("explore", { view: "dashboards" });
      app.reload();
    }),
  ];
  load();
  return { node, tools, addNumber: () => numberForm(app, null, async (table, settings) => {
    await saving;
    await app.act("add_to_dashboard", { name, table, settings });
    state = null;
    await load();
  }) };
}
