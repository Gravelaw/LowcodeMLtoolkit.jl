// The shell: address, sidebar, top bar and which page is shown. Address form: #/project/page/tab?table=name
import { button, card, chip, closer, dialog, empty, facts, field, form, get, h, input, note, post, problem, put, run, s, select, table, toast, url, when } from "./core.js";
import { dataPage, explorerPage, transformPage } from "./pages-data.js";
import { visualizePage } from "./pages-analysis.js";
import { deployPage, modelsPage, monitorPage, studioPage } from "./pages-model.js";

const ICONS = {
  explorer: "M3 4h18v16H3zM9 4v16M3 9h6",
  data: "M3 4h18v16H3zM3 9h18M9 9v11",
  transform: "M3 8h5v8H3zM16 8h5v8h-5zM8 12h8",
  visualize: "M4 3v17h17M8 15l3-5 4 3 4-7",
  studio: "M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M12 7v5l3 2",
  models: "M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5l8-4.5M12 12v9",
  deploy: "M4 4h16v16H4zM8 12h8M13 9l3 3-3 3",
  monitor: "M3 12h4l3-8 4 16 3-8h4",
  settings: "M4 7h10M18 7h2M4 17h2M10 17h10M14 5v4M8 15v4",
};
const PAGES = {
  explorer: ["Explorer", explorerPage],
  data: ["Data", dataPage],
  transform: ["Transform", transformPage],
  visualize: ["Visualize", visualizePage],
  studio: ["ML Studio", studioPage],
  models: ["Models", modelsPage],
  deploy: ["Deploy", deployPage],
  monitor: ["Monitor", monitorPage],
};
const app = { info: null, id: null, view: null };

// ---- moving around

export function address(page, tab = "", query = {}, project = app.id) {
  const rest = Object.entries(query).filter(([, v]) => v != null && String(v) !== "");
  return `#/${url(project)}/${page}${tab ? `/${tab}` : ""}${rest.length ? `?${new URLSearchParams(rest)}` : ""}`;
}
app.address = address;
app.go = (page, tab, query) => {
  const next = address(page, tab, query);
  if (location.hash === next) return show();
  location.hash = next;
};
app.home = () => `projects/${url(app.id)}`;
app.act = (action, params) => post(`${app.home()}/actions/${action}`, params);
app.run = (kind, params, title) => run(app.id, kind, params, title);
app.reload = () => show(false);
/** Keep a result for the report. */
app.keep = async (finding) => {
  await put(`${app.home()}/findings/${crypto.randomUUID()}`, finding);
  toast("Added to the report.");
};

let turn = 0;
async function show(moveFocus = true) {
  const mine = ++turn;
  const [path, search] = location.hash.slice(2).split("?");
  const [project, page = "explorer", tab = ""] = path.split("/").map(decodeURIComponent);
  const main = document.getElementById("main");
  try {
    app.info = await get("app");
    app.id = project || null;
    app.query = Object.fromEntries(new URLSearchParams(search));
    app.view = app.id ? await get(app.home()) : null;
    if (mine !== turn) return;
    shell(page);
    const found = page === "settings" ? settingsPage() : app.id ? PAGES[page]?.[1](app, tab) : projectsPage();
    if (!found) throw new Error("There is no such page.");
    const shown = await found;
    if (mine !== turn) return;
    const title = h("h1", { tabindex: -1 }, shown.title);
    main.replaceChildren(...[
      h("div", { class: "page-head" }, h("div", null, title, h("p", { class: "soft" }, shown.subtitle)), h("div", { class: "row" }, shown.actions)),
      shown.tabs && h("nav", { class: "tabs", "aria-label": "Sections" }, shown.tabs.map(([key, label]) =>
        h("a", { href: address(page, key, app.query), "aria-current": key === shown.tab ? "page" : null }, label))),
      shown.body,
    ].flat().filter(Boolean));
    document.title = `${shown.title} · lowcodeml`;
    if (moveFocus) {
      main.scrollTop = 0;
      title.focus();
    }
  } catch (error) {
    if (mine !== turn) return;
    if (!app.info) shell(page);
    main.replaceChildren(h("h1", { tabindex: -1 }, "This could not be opened"), problem(error), h("p", null, h("a", { href: "#/" }, "Go to your projects")));
  }
}

// ---- sidebar and top bar

const icon = (name) => s("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linejoin": "round", "aria-hidden": "true" }, s("path", { d: ICONS[name] }));

function shell(page) {
  const link = (key, label) => h("a", { href: address(key), "aria-current": key === page ? "page" : null }, icon(key), label);
  const group = (title, keys) => [h("div", { class: "nav-title" }, title), keys.map((k) => link(k, PAGES[k][0]))];
  document.getElementById("sidebar").replaceChildren(...[
    h("a", { class: "brand", href: "#/", style: { background: "none" } }, h("img", { src: "icon.svg", alt: "" }), "lowcodeml"),
    app.id && button([app.id, h("small", null, "Local project · Switch")], () => (location.hash = "#/"), "switcher"),
    app.id && [group("WORKSPACE", ["explorer", "data", "transform", "visualize", "studio"]), group("OPERATE", ["models", "deploy", "monitor"])],
    h("div", { class: "side-foot" },
      h("a", { href: app.id ? address("settings") : "#//settings", "aria-current": page === "settings" ? "page" : null }, icon("settings"), "Settings"),
      app.info && h("div", { class: "runtime" }, h("b", null, "● Local runtime"), h("br"), `${app.info.machine.cores} cores · ${app.info.machine.memory_gb} GB · offline`)),
  ].flat(5).filter(Boolean));
  const dark = document.documentElement.dataset.theme === "dark";
  document.getElementById("topbar").replaceChildren(
    h("div", { class: "crumbs" }, app.id ? `Projects / ${app.id} / ${PAGES[page]?.[0] ?? "Settings"}` : "Projects"),
    ...(app.id ? [button("Go to…", jump, "", { title: "Ctrl K" })] : []),
    button(dark ? "Light mode" : "Dark mode", () => {
      document.documentElement.dataset.theme = dark ? "light" : "dark";
      localStorage.setItem("theme", dark ? "light" : "dark");
      shell(page);
    }),
    chip("Local only", "good"),
  );
}

/** Find a page, table, column or run by typing part of its name. */
function jump() {
  if (!app.id || document.querySelector("dialog")) return;
  const places = [
    ...Object.entries(PAGES).map(([key, [label]]) => ["Page", label, address(key)]),
    ...Object.entries(app.view.tables).flatMap(([t, info]) => [
      ["Table", t, address("data", "table", { table: t })],
      ...Object.keys(info.types).map((c) => ["Column", `${c} (${t})`, address("data", "schema", { table: t, column: c })]),
    ]),
  ];
  const list = h("ul", { class: "files" });
  const box = input("", { "aria-label": "Search", placeholder: "Page, table, column or run", oninput: () => refresh() });
  const found = dialog("Go to", [box, list], [closer("Close")]);
  function refresh() {
    const wanted = box.value.toLowerCase();
    const hits = places.filter(([, name]) => name.toLowerCase().includes(wanted)).slice(0, 30);
    list.replaceChildren(...(hits.length ? hits.map(([kind, name, to]) => h("li", null, button([chip(kind), " ", name], () => {
      found.close();
      location.hash = to;
    }))) : [h("li", { class: "soft" }, "Nothing matches.")]));
  }
  box.addEventListener("keydown", (e) => e.key === "Enter" && list.querySelector("button")?.click());
  refresh();
  box.focus();
  get(`${app.home()}/runs`).then((runs) => {
    places.push(...runs.map((r) => ["Run", `${r.id} ${r.label}`, address("studio", "runs", { run: r.id })]));
    refresh();
  });
}

// ---- pages without a project

function projectsPage() {
  const open = (id) => (location.hash = `#/${url(id)}/explorer`);
  return {
    title: "Projects",
    subtitle: `Each project is a folder in ${app.info.workspace}`,
    actions: button("New project", newProject, "main"),
    body: app.info.projects.length
      ? card("Your projects", table([
        { key: "id", label: "Name" },
        { key: "task", label: "Purpose", render: (p) => p.error ?? TASK_WORDS[p.task] },
        { key: "tables", label: "Tables", num: true },
        { key: "created", label: "Created", render: (p) => (p.created ? when(p.created) : "–") },
      ], app.info.projects, { pick: (p) => open(p.id) }))
      : empty("Start with a data file", "A project keeps your data, charts, tests and models together in one folder on this computer.", button("New project", newProject, "main")),
  };
}
export const TASK_WORDS = {
  analysis: "Answer questions about data",
  classification: "Predict one of two outcomes",
  regression: "Predict a number",
};
app.taskWords = TASK_WORDS;

function newProject() {
  const name = input("", { required: true, maxlength: 64, placeholder: "churn 2025" });
  const task = select(Object.entries(TASK_WORDS), "analysis");
  const { close } = dialog("New project", form("Create project", async () => {
    const made = await post("projects", { name: name.value, task: task.value });
    close();
    location.hash = `#/${url(made.project)}/data`;
  }, field("Name", name, "Used as the folder name."), field("What do you want to do?", task, "You can change this later.")), [closer()]);
}

async function settingsPage() {
  const { machine, roots, version, workspace } = app.info;
  const gpu = h("dd", null, button("Check", async () => {
    const found = await get("gpu");
    gpu.replaceChildren(found.usable ? chip("NVIDIA GPU works", "good") : found.reason);
  }));
  const purpose = select(Object.entries(TASK_WORDS), app.view?.task);
  const audit = app.id ? await get(`${app.home()}/audit`) : null;
  return {
    title: "Settings",
    subtitle: `lowcodeml ${version}`,
    body: h("div", { class: "stack" },
      h("div", { class: "pair" },
        card("This computer",
          h("dl", { class: "facts" }, facts([
            ["Processor cores", machine.cores], ["Memory", `${machine.memory_gb} GB`], ["Limit for one job", `${machine.job_limit_gb} GB`],
          ]).childNodes, h("dt", null, "GPU"), gpu)),
        card("Folders the app may open", table([{ key: "name", label: "Name" }, { key: "path", label: "Folder" }], Object.entries(roots).map(([name, path]) => ({ name, path }))),
          h("p", { class: "soft small" }, "Projects are created in ", h("span", { class: "mono" }, workspace), ". To allow another folder, start the app with ", h("span", { class: "mono" }, "lowcodeml ui --root FOLDER"), "."))),
      app.view && card("Project purpose", form("Save", async () => {
        await app.act("task", { task: purpose.value });
        toast("Saved.");
        app.reload();
      }, field("What do you want to do?", purpose, "Changing this clears the current split."))),
      audit && card(["Audit log", audit.intact ? chip("Chain intact", "good") : chip("Changed after writing", "bad")],
        audit.intact ? null : note("bad", "An entry was edited or removed", "Do not rely on this log as evidence."),
        table([
          { key: "time", label: "When", render: (e) => when(e.time) }, { key: "event", label: "Event" },
          { key: "detail", label: "Detail", wrap: true },
        ], audit.events.toReversed().map(({ time, event, previous, ...rest }) => ({ time, event, detail: Object.entries(rest).filter(([, v]) => v != null && String(v) !== "").map(([k, v]) => `${k}: ${v}`).join(", ") }))))),
  };
}

addEventListener("hashchange", () => show());
addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    jump();
  }
});
show();
