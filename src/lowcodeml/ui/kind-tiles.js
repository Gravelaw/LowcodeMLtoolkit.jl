// The field "Kind of chart": a button with the chosen one, which opens all of them as small pictures with their usual
// names. What a chart shows and needs stands in a card beside the picture that is pointed at or has the focus. On a
// phone, and wherever there is nothing to point with, the pictures are lines, each with a button that explains it.
// Names and explanations come from the server (chartkinds.py), the drawings from kind-pictures.js.
import { button, h, input, plural, s } from "./core.js";
import { icon } from "./icons.js";
import { PICTURES } from "./kind-pictures.js";

const WIDE = 660, CARD = 300, GAP = 12, LINES = matchMedia("(width < 700px), (hover: none)");
const LAYERS = ["m", "l", "a", "b", "t", "s"]; // from the back to the front
let known = null;

/** Every kind with its explanation: {kinds: [{kind, title, says, question, needs, group, also}], groups}. Asked for once. */
export const allKinds = (app) => (known ??= app.act("chart_kinds", {}).catch((error) => {
  known = null;
  throw error;
}));
export const pictureOf = (kind) => s("svg", { class: "kind-picture", viewBox: "0 0 48 32", "aria-hidden": "true" }, LAYERS.map((layer) => PICTURES[kind]?.[layer] && s("path", { class: layer, d: PICTURES[kind][layer] })));

let count = 0;
/**
 * The field. `onpick(kind)` runs when somebody chooses one. `show({kind, fits, best})` says which one is drawn, which
 * ones the columns can be drawn as, and which of them fits best.
 */
export function kindField(app, onpick) {
  const id = `kinds-${(count += 1)}`, name = "Kind of chart";
  let all = [], groups = [], now = { kind: "", fits: [], best: null }, every = false, hits = null, tiles = [], at = null, asked = 0;
  const of = (kind) => all.find((k) => k.kind === kind);

  const words = h("b"), sample = h("span", { class: "kind-now" }), says = h("small", { id: `${id}-says` });
  const opener = h("button", { type: "button", class: "choice", popovertarget: id, "aria-label": name, "aria-describedby": says.id }, sample, words);
  const fitting = button("", () => turn(false)), whole = button("", () => turn(true));
  const search = input("", { type: "search", "aria-label": "Find a kind of chart", placeholder: "Find: heatmap, pairplot, kde", autocomplete: "off", oninput: () => find(), onchange: (e) => e.stopPropagation(), onkeydown: (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault(); // it would send the form
    tiles[0]?.click();
  } });
  const said = h("p", { class: "unseen", role: "status" }), list = h("div", { class: "kind-list" }), card = h("div", { class: "kind-card", id: `${id}-card`, role: "tooltip", hidden: true });
  const sheet = h("div", { class: "kind-sheet" }, h("div", { class: "kind-head" }, fitting, whole, search), said, list), menu = h("div", { id, popover: "auto", class: "kind-menu", role: "group", "aria-label": name }, sheet, card);

  const about = (k) => [h("p", null, k.says), h("p", null, h("small", null, `Answers: ${k.question}`), h("small", null, `Needs ${k.needs}.`), k.also && h("small", null, `Also called ${k.also}.`), !fits(k.kind) && h("small", null, "Your columns don’t fit it, so choosing it fills in others."))];
  const fits = (kind) => now.fits.includes(kind);

  // ---- the card beside a tile

  function point(tile) {
    for (const one of tiles) one.classList.toggle("at", one === tile);
    at?.removeAttribute("aria-describedby");
    at = tile;
    card.hidden = !tile || LINES.matches;
    if (card.hidden) return;
    const k = of(tile.dataset.kind);
    card.replaceChildren(h("b", null, k.title), ...about(k));
    tile.setAttribute("aria-describedby", card.id);
    const box = sheet.getBoundingClientRect(), under = menu.classList.contains("under");
    card.style.top = under ? "" : `${Math.max(0, Math.min(tile.getBoundingClientRect().top - box.top, box.height - card.offsetHeight))}px`;
  }

  // ---- the tiles

  function tile(k) {
    const node = h("button", { type: "button", class: "kind-tile", tabindex: -1, "data-kind": k.kind, "aria-current": k.kind === now.kind ? "true" : null, onclick: () => {
      menu.hidePopover();
      opener.focus({ preventScroll: true });
      if (k.kind !== now.kind) onpick(k.kind);
    } }, pictureOf(k.kind), h("span", null, k.title), k.kind === now.best && [" ", h("small", null, "Fits best")]);
    node.addEventListener("pointerenter", () => point(node));
    node.addEventListener("focus", () => {
      for (const one of tiles) one.tabIndex = one === node ? 0 : -1;
      point(node);
    });
    tiles.push(node);
    if (!LINES.matches) return h("li", null, node);
    const more = h("div", { class: "kind-about", id: `${id}-${k.kind}`, hidden: true }, about(k)), explain = h("button", { type: "button", class: "icon-only", "aria-label": `What is a ${k.title}?`, "aria-expanded": "false", "aria-controls": more.id, onclick: () => {
      more.hidden = !more.hidden;
      explain.setAttribute("aria-expanded", String(!more.hidden));
    } }, icon("about", 20));
    return h("li", null, node, explain, more);
  }
  const part = (title, kinds) => kinds.length > 0 && [title && h("h2", null, title), h("ul", null, kinds.map(tile))];

  function draw() {
    point(null);
    tiles = [];
    for (const [node, on] of [[fitting, !every], [whole, every]]) node.setAttribute("aria-pressed", String(on && !hits));
    fitting.textContent = `Fits your columns (${now.fits.length})`;
    whole.textContent = `All ${all.length}`;
    const shown = hits ? all.filter((k) => hits.some((one) => one.drawn && one.kind === k.kind)) : every ? all : now.fits.map(of);
    if (hits) shown.sort((a, b) => place(a.kind) - place(b.kind));
    // Of a chart that is not drawn: why, and what shows the same, ready to choose.
    const others = hits?.filter((one) => !one.drawn && (!shown.length || one.exact)) ?? [], instead = [...new Set(others.filter((one) => one.drawn === false).map((one) => one.kind))].filter((kind) => !shown.some((k) => k.kind === kind)).map(of);
    const parts = hits || !every ? [part("", shown)] : groups.map((group) => part(group, all.filter((k) => k.group === group)));
    list.replaceChildren(...[...others.map((one) => h("p", null, h("b", null, `${one.title}:`), " ", one.why)), ...parts.flat(), ...(part("Instead", instead) || []), hits && !hits.length && h("p", null, "No chart goes by this name.")].flat().filter(Boolean));
    if (hits) said.textContent = [`${plural(shown.length, "kind")} found.`, ...others.map((one) => `${one.title}: ${one.why}`)].join(" ");
    const first = tiles.find((one) => one.dataset.kind === now.kind) ?? tiles[0];
    if (first) first.tabIndex = 0;
  }
  const place = (kind) => hits.findIndex((one) => one.drawn && one.kind === kind);
  function turn(to) {
    [every, hits, search.value, said.textContent] = [to, null, "", ""];
    draw();
  }
  async function find() {
    const mine = ++asked, text = search.value.trim(), found = text ? await app.act("find_kind", { text }).catch(() => []) : null;
    if (mine !== asked) return;
    hits = found;
    if (!hits) said.textContent = "";
    draw();
  }

  // ---- opening it, and the keys

  /** Below the field, or higher where the window ends. The card stands beside the pictures, or below them. */
  function put() {
    const from = opener.getBoundingClientRect(), wide = Math.min(WIDE, innerWidth - 24), beside = innerWidth - 24 >= wide + GAP + CARD;
    const high = Math.min(Math.max(innerHeight - from.bottom - 18, 460), innerHeight - 24);
    menu.classList.toggle("under", !beside);
    menu.classList.toggle("by-line", LINES.matches);
    menu.style.left = `${Math.max(12, Math.min(from.left, innerWidth - 12 - wide - (beside ? GAP + CARD : 0)))}px`;
    menu.style.top = `${Math.max(12, Math.min(from.bottom + 6, innerHeight - 12 - high))}px`;
    menu.style.setProperty("--high", `${high}px`);
  }
  const follow = (e) => menu.contains(e.target) || put();
  menu.addEventListener("beforetoggle", (e) => {
    const opens = e.newState === "open";
    if (opens) {
      put();
      turn(!fits(now.kind));
    }
    (opens ? addEventListener : removeEventListener)("scroll", follow, true);
    (opens ? addEventListener : removeEventListener)("resize", put);
  });
  menu.addEventListener("toggle", (e) => {
    if (e.newState !== "open") return point(null);
    if (menu.contains(document.activeElement)) return; // somebody is in the search already
    const here = tiles.find((one) => one.dataset.kind === now.kind) ?? tiles[0];
    here?.focus();
    here?.scrollIntoView({ block: "nearest" });
  });
  /** The tile above or below, also where a heading lies between them. */
  function beyond(tile, way) {
    const middle = (n) => { const b = n.getBoundingClientRect(); return [b.left + b.width / 2, b.top]; }, [x, y] = middle(tile);
    const there = tiles.map((n) => [n, ...middle(n)]).filter(([, , top]) => way * (top - y) > 4), row = way * Math.min(...there.map(([, , top]) => way * top));
    return there.filter(([, , top]) => Math.abs(top - row) < 4).sort((a, b) => Math.abs(a[1] - x) - Math.abs(b[1] - x))[0]?.[0];
  }
  menu.addEventListener("keydown", (e) => {
    const { key, target } = e, i = tiles.indexOf(target);
    if (key === "Escape" && !card.hidden) {
      e.preventDefault(); // the first one only takes the card away
      return void (card.hidden = true);
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    let to;
    if (target === search) to = key === "ArrowDown" ? tiles.find((one) => one.tabIndex === 0) : undefined;
    else if (i < 0) return;
    else if (key === "ArrowDown") to = beyond(target, 1);
    else if (key === "ArrowUp") to = beyond(target, -1) ?? search;
    else if (key === "ArrowRight" || key === "ArrowLeft") to = LINES.matches ? undefined : tiles[i + (key === "ArrowRight" ? 1 : -1)];
    else if (key === "Home" || key === "End") to = tiles.at(key === "Home" ? 0 : -1);
    else if (key.length === 1 && key !== " ") to = [...tiles.slice(i + 1), ...tiles.slice(0, i + 1)].find((one) => of(one.dataset.kind).title.toLowerCase().startsWith(key.toLowerCase())) ?? target;
    if (!to) return void (key.startsWith("Arrow") && target !== search && e.preventDefault());
    e.preventDefault();
    to.focus();
  });

  const node = h("div", { class: "field" }, h("div", { class: "of-many" }, h("span", null, name)), opener, says, menu);
  return {
    node, fits,
    get value() { return now.kind; },
    /** Resolves once the names are there. */
    async show(next) {
      if (!all.length) ({ kinds: all, groups } = await allKinds(app));
      now = { ...now, ...next };
      const k = of(now.kind);
      if (!k) return;
      words.textContent = k.title;
      says.textContent = k.says;
      sample.replaceChildren(pictureOf(k.kind));
      opener.dataset.kind = k.kind;
      opener.setAttribute("aria-label", `${name}: ${k.title}`);
    },
  };
}
