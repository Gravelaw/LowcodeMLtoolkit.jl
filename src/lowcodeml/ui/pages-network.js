// The network builder: blocks at the left, the drawing in the middle, the settings of the chosen block at the right.
// Also the part of the Model page that trains a network, and the picture of one in a run.
import { button, checkbox, checks, choice, closer, copyText, dialog, edge as paneEdge, empty, field, fold, form, fullScreen, h, heightOf, highest, input, list, lowerEdge, notice, num, picks, plural, problem, room, section, select, table, tell, tick, toast, url, when, byProject } from "./core.js";
import { bars, chart, heatmap } from "./charts.js";
import { columnPicker } from "./columns.js";
import { icon } from "./icons.js";
import { STEP_DOWN, lossName, after, arrange, before, bendName, brief, canvas, downstream, inOrder, nameOf, picture, places } from "./network-canvas.js";
import { fill as fillIn, searchForm } from "./tuning.js";
import { savedDialog } from "./saved.js";

// ---- words

/** What the list at the left says about a block, in very few words. */
const HINTS = {
  input: "what the table holds", embedding: "for many labels", tokens: "what Attention reads", dense: "the usual layer", attention: "compares lines", activation: "bends the numbers",
  readings: "a log, in order", recurrent: "reads line by line", window: "short patterns", per_step: "for whole forecasts", cut: "pieces of a series", neighbours: "smooths a series",
  normalize: "keeps one scale", dropout: "less learning by heart", factor: "some count more", join: "brings paths together", pool: "after Attention", output: "the prediction",
};
const GROUPS = [["layer", "Layers"], ["shape", "Between layers"], ["path", "Paths"], ["own", "Several in one"], ["start", "Beginnings"], ["end", "End"]];
const FIELDS = {
  part: "Part of the series", length: "Lines in each piece", columns: "Columns", units: "Units", activation: "Activation", heads: "Heads", kind: "Activation", over: "Normalize", rate: "Share to ignore", how: "Bring together", repeat: "Times in a row", size: "Numbers for each", numbers: "Numbers go in as",
  share: "Share of the rows it should hold", slope: "Slope below zero", alpha: "How far below zero it goes", like: "Width", times: "Times that", hides: "Ignore", smoothing: "Share of doubt in each class", starts_at: "Before learning, it answers", dropout: "Share of looks to ignore", waves: "Waves for each column", ranges: "Ranges for each column", frequency: "Speed of the waves at the start", bias: "Add a constant", start: "Weights begin", penalty: "Penalty for large weights, times the usual", speed: "Speed of learning, times the usual",
  loss: "Loss, what it learns to get right", level: "Level, 0.9: 9 in 10 stay below", extreme_from: "Extreme from this distance, in usual spreads", focus: "Focus on the hard rows", members: "Members, networks that learn side by side",
  latest: "The latest reading is", longest: "Longest series", memory: "Kind of memory", layers: "Layers", direction: "Reads", gives: "Gives on", window: "Lines at a time", gaps: "Distance between them", sees: "Looks at", order: "Order of the lines",
  momentum: "How quickly the averages follow", epsilon: "Smallest spread", learned: "Learn a scale and a shift", learns: "Learns",
};
const FIELD_HINTS = {
  part: "In a forecast of whole series, the past is what is known up to the start. Ahead is what is known in advance about each period to forecast.", length: "The number of lines must divide by it. 7 makes a line for each week of daily values.",
  units: "How many numbers this layer gives on. 0: as many as come in.", heads: "How many comparisons are made side by side.", rate: "0.2 ignores one number in five while learning. Predictions use all of them.", repeat: "Each one learns weights of its own.",
  share: "0.8: eight in ten real values should lie between the low and the high answer. The run says how many really did.",
  alpha: "ELU ends at this number below zero. 1 is usual.", like: "Follow another width, and the block fits wherever you put it.", times: "2 is twice as wide. Residual networks often widen their inside.",
  hides: "Whole lines teach Attention not to lean on a single column or moment.", smoothing: "0.1 lets it learn 90% yes instead of a plain yes, so it is less sure of itself. Its chances then lie closer to the middle. Only while it learns. Known as label smoothing.",
  starts_at: "With a rare class, the first rounds then do not go into learning how rare it is. Class weights count.",
  slope: "What Leaky ReLU lets through of numbers below zero. 0 is the plain ReLU.", dropout: "While learning, each line overlooks this share of the others.", waves: "More waves can follow finer patterns.", ranges: "Each column is cut so that about as many rows fall into each range. More can follow finer patterns, and need more rows.", frequency: "Larger finds quicker ups and downs, and learns noise more easily.",
  bias: "One learned number per unit that is added. A Normalize right behind makes it needless.", start: "The random values before learning. Known as initialization.",
  penalty: "Multiplies the penalty of the training for this block. 0: none. Known as weight decay.", speed: "Multiplies the size of a step for this block. Known as learning rate.", learns: "No keeps the weights as they begin.",
  loss: "The network makes this small while it learns. The score that compares runs is chosen with each run, and can be another one.", focus: "0.1 is almost cross-entropy. Larger lets the rows it already gets right count less. Known as gamma.",
  members: "The answer is the average of all. They share most weights, so the network hardly grows, but 8 can take 8 times as long. Try 8 on a processor and 32 on a graphics card. Known as an ensemble.",
  latest: "speed_back_1 is the latest one. For sales_1 to sales_12 from January on, it is the highest number.", longest: "The oldest readings beyond it are left out. 0: all of them.", memory: "They mostly do equally well. LSTM has more weights and takes longer.", layers: "Each further layer reads what the one before it says.",
  direction: "Both ways doubles the numbers that it gives on.", gives: "Every line lets Attention, a sliding window or another memory go on from here.", window: "How many neighbouring lines it sees at once.", gaps: "1: right beside each other. 2 leaves one out in between, and so sees further.", order: "Columns have no order. Readings over time do.",
  momentum: "The share that each step adds to the averages that predictions use.", epsilon: "Keeps columns that hardly vary from being blown up.", learned: "Lets the network undo the common scale where that helps.",
};
// What the settings are called in PyTorch, for people who look them up there.
const IN_PYTORCH = {
  alpha: "alpha", hides: "Dropout, Dropout1d", smoothing: "label_smoothing",
  units: "out_features", size: "embedding_dim", slope: "negative_slope", heads: "num_heads", dropout: "dropout", rate: "p", over: "BatchNorm1d, LayerNorm, RMSNorm", momentum: "momentum", epsilon: "eps", learned: "affine", bias: "bias",
  memory: "GRU, LSTM", layers: "num_layers", direction: "bidirectional", window: "kernel_size", gaps: "dilation",
  start: "kaiming_normal_, xavier_normal_", penalty: "weight_decay", speed: "lr", learns: "requires_grad",
};
const VALUES = {
  relu: "ReLU, the usual one", gelu: "GELU, a smoother ReLU", silu: "SiLU, a smoother ReLU", selu: "SELU", leaky_relu: "Leaky ReLU", elu: "ELU, bends softly below zero", mish: "Mish, a smoother ReLU", softplus: "Softplus, always above zero", prelu: "PReLU, learns its slope below zero", softmax: "Softmax, shares that add up to 1", tanh: "tanh, between -1 and 1", sigmoid: "Sigmoid, between 0 and 1", none: "None, a straight layer",
  batch: "over the rows of a step (batch)", layer: "within each row (layer)", rms: "by the size of each row (RMS)", beside: "Side by side", add: "Add them up", multiply: "Multiply them", take_away: "Take the others from the first", likeness: "How alike two paths are (cosine)", average: "Their average", largest: "The largest", last: "The last one", all: "All of them, side by side",
  yes: "Yes", no: "No", auto: "To suit the activation", he: "He, for ReLU", glorot: "Glorot (Xavier), for tanh and sigmoid",
  squared: "Squared error, aims for the average", huber: "Huber, extreme values count less", absolute: "Absolute error, aims for the middle", percentage: "Error in percent", quantile: "A low or high level (quantile)", poisson: "Poisson, for counts", tweedie: "Tweedie, for amounts with many zeros",
  cross_entropy: "Cross-entropy, for chances", focal: "Focal, for rare outcomes", range: "A range: low, middle and high",
  straight: "one weight each", waves: "waves, for patterns that repeat or jump", ranges: "ranges, for jumps and bends",
};
// Where the same value means something else in one setting.
const VALUES_OF = {
  part: { all: "All of it", past: "The past", ahead: "The periods ahead" }, latest: { first: "Number 1", last: "The highest number" }, memory: { gru: "GRU, the usual one", lstm: "LSTM" }, direction: { forward: "From the oldest to the latest", both: "Both ways" },
  gives: { last: "What it knows at the end", every: "What it knows at every line" }, sees: { earlier: "Only earlier lines", around: "Lines on both sides" },
  like: { units: "This many units", input: "As wide as what comes in", block: "As wide as what comes into this block" }, hides: { numbers: "Single numbers", lines: "Whole lines" }, starts_at: { zero: "The same for every class", share: "The usual share of each class" },
  order: { none: "Does not matter", waves: "Counted back from the last (waves)", learned: "Learned for each place" },
};
/** The settings of the training, in the words of the Model page. */
export const TRAINING = {
  learning_rate: "Size of a step", weight_decay: "Penalty for large weights", batch_size: "Rows per step, 0 for automatic", max_epochs: "Rounds, at most", patience: "Rounds without progress before it stops", optimizer: "Way of learning", schedule: "Step size over time", momentum: "Share of the last step to keep", gradient_limit: "Longest gradient allowed, 0 for any", warm_up: "Rounds of small steps first, 0 for none", average_weights: "Answer with the average of the last weights", second_memory: "How long it remembers past gradients (beta 2)", refit: "Learn from the left-out rows at the end", device: "Runs on",
  rebuild_first: "Rounds of learning the rows first, 0 for none", noise: "Share of values hidden meanwhile", noise_kind: "Hide a value by",
};
export const TRAINING_CHOICE = { adamw: "AdamW, the usual one", sgd: "SGD with momentum", muon: "Muon, for the weights between layers", careful: "Smaller when it stops improving", steady: "Always the same", falling: "Falls to zero, over all rounds", yes: "Yes", no: "No", swap: "Taking it from another row", blank: "Leaving it at the average" };

const said = (text) => `${text[0].toUpperCase()}${text.slice(1)}`;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const copy = (value) => JSON.parse(JSON.stringify(value));
const labelOf = (kind, key) => (kind === "activation" && key === "kind" ? "Activation" : FIELDS[key] ?? key);
/** A value of a setting in words. */
const wordOf = (rule, value, key) => (rule.choices ? (rule.words ?? VALUES_OF[key])?.[value] ?? VALUES[value] ?? value : num(value));
/** The kinds of blocks. The answer offers only a loss that suits the target of this project. */
function partsOf(app) {
  const { parts } = app.info.networks, { settings } = parts.output, may = settings.loss.for[app.view.task === "forecasting" ? "regression" : app.view.task];
  if (!may) return parts;
  const loss = { ...settings.loss, choices: may, usual: may[1], words: { auto: `${said(lossName(may[1]))}, the usual one` } };
  const fits = Object.fromEntries(Object.entries(settings).filter(([, rule]) => !rule.only || rule.only === app.view.task));
  return { ...parts, output: { ...parts.output, settings: { ...fits, loss } } };
}
/** A choice of values. One that no longer suits is still shown, so that it can be changed. */
const choiceOf = (rule, value, use, key) => select([...new Set([...rule.choices, value])].map((c) => [c, wordOf(rule, c, key)]), value, use);
/** Whether a setting has any effect, given the others of its block. */
const counts = (rule, all) => Object.entries(rule.when ?? {}).every(([key, values]) => values.includes(all[key]));
/** What a block gives on, short enough to stand beside its arrow. */
const sizesOf = (found) => Object.fromEntries((found?.layers ?? []).map((l) => [l.node, l.out]));

// ---- the page

const drafts = byProject(new Map()); // by project and network, so nothing that was drawn is lost by looking at another page
const draftKey = (app, name) => `${app.id}/${name}`;
/** Whether a drawing has changes that are not saved. */
export const unsavedNetwork = () => [...drafts.values()].some((d) => d.changed());

export async function networkPage(app) {
  const { name, from } = app.query, known = await app.act("networks", {});
  if (!name && !from) return startPage(app, { ...known, parts: partsOf(app) });
  const key = draftKey(app, name ?? `new ${from}`);
  if (!drafts.has(key)) {
    const start = known.templates.find((t) => t.name === from);
    const saved = name ? await app.act("get_network", { network: name }) : null;
    drafts.set(key, builder(app, { key, name: saved?.name ?? null, version: saved?.version ?? null, versions: saved?.versions ?? [], graph: saved?.graph ?? copy(start?.graph ?? { format: 1, nodes: [{ id: "input_1", kind: "input", settings: {} }, { id: "output", kind: "output", settings: {} }], edges: [["input_1", "output"]], blocks: {} }) }));
  }
  const draft = drafts.get(key);
  draft.shown(app, known);
  if (app.query.version && Number(app.query.version) !== draft.state.version) await draft.version(Number(app.query.version));
  return { title: `Network ${draft.state.name ?? "without a name yet"}`, heading: draft.heading, about: "Blocks and arrows, from the columns at the top to the answer at the bottom.", actions: draft.actions, body: draft.node };
}

function startPage(app, { networks, templates, recommended, blocks, parts, pytorch }) {
  const card = (title, about, to, graph, why) => h("li", null, h("h2", null, h("a", { href: to }, title)), why && h("p", null, h("span", { class: "tag" }, "Recommended here"), ` ${why}`), graph && picture(graph, parts, { height: 170 }), h("p", null, about));
  const mine = networks.map((n) => {
    const spot = h("div");
    if (n.damaged) return h("li", null, h("h2", null, n.name), h("p", null, "The file of this network is damaged."));
    app.act("get_network", { network: n.name }).then(({ graph }) => spot.replaceChildren(picture(graph, parts, { height: 170 })), () => {});
    const waits = drafts.get(draftKey(app, n.name))?.changed();
    return h("li", null, h("h2", null, h("a", { href: app.address("model", { view: "network", name: n.name }) }, n.name)), spot,
      h("p", null, `Version ${n.version}, ${when(n.created)}${n.note ? `: ${n.note}` : ""}${waits ? ". Has changes that are not saved" : ""}`),
      h("div", { class: "row above" }, h("a", { href: app.address("model", { network: n.name }) }, "Train it"), button("Delete…", () => remove(n), "text", { "aria-label": `Delete ${n.name}` })));
  });
  const remove = (n) => {
    const { close } = dialog(`Delete the network ${n.name}?`, h("p", null, `${n.versions.length > 1 ? `All ${n.versions.length} versions are` : "It is"} deleted. Runs that learned with it keep their own copy, and go on working.`), [(shut) => button("Delete", async () => {
      await app.act("delete_network", { name: n.name });
      drafts.delete(draftKey(app, n.name));
      shut();
      app.reload();
      toast(`${n.name} is deleted.`);
    }, "delete"), closer("Cancel")]);
    return close;
  };
  const forget = (b) => dialog(`Delete the block ${b.name}?`, h("p", null, "Networks that use it keep their own copy and go on working. You can no longer put it into new ones, in any project."), [(shut) => button("Delete", async () => {
    await app.act("delete_block", { name: b.name });
    shut();
    app.reload();
    toast(`${b.name} is deleted.`);
  }, "delete"), closer("Cancel")]);
  return {
    title: "Networks", heading: "Build a neural network", about: "Put blocks together, connect them with arrows, and train the result like every other model.",
    actions: [h("a", { href: app.address("model") }, "Back to the models")],
    body: [
      pytorch && notice("warn", pytorch.replace("Training a network of your own needs PyTorch, which is not installed.", "You can draw and check networks now. Training them needs PyTorch, which is not installed.")),
      networks.length > 0 && section("Your networks", null, h("ul", { class: "cards" }, mine)),
      section(networks.length ? "Begin a new one" : "Begin with one of these", null, h("p", null, "Each can be trained as it is, and changed as you like."), h("ul", { class: "cards" }, [...templates].sort((a, b) => (b.name === recommended.name) - (a.name === recommended.name)).map((t) => card(t.label, t.about, app.address("model", { view: "network", from: t.name }), t.graph, t.name === recommended.name && recommended.why)),
        card("Empty sheet", "Only the columns and the answer. Everything between them is yours.", app.address("model", { view: "network", from: "empty" }), null))),
      section("Blocks to use again", button("Saved…", () => savedDialog(app, "block", { changed: () => app.reload() }), "", { title: "Save blocks as files, or add one from a file" }), h("p", null, "Several blocks that you choose on the drawing can be saved as one. It then stands in the list of blocks, in every project on this computer."),
        h("ul", { class: "cards" }, blocks.map((b) => h("li", null, h("h2", null, b.name), picture(b, parts, { height: 170 }), h("p", null, b.about), h("div", { class: "row above" }, h("small", null, b.built_in ? "Comes with the app" : `Your own, version ${b.version}`), !b.built_in && button("Delete…", () => forget(b), "text", { "aria-label": `Delete the block ${b.name}` })))))),
    ].filter(Boolean),
  };
}

/** One network on the canvas, with its way back. It stays as it is while somebody looks at other pages. */
function builder(app, state) {
  let known = null, saved = JSON.stringify(state.graph), found = null, asked = 0, waiting = null, clip = null;
  const past = [], future = [];
  let picked = new Set(), edge = null, lastEdit = null;
  const heading = h("span"), actions = h("div", { class: "acts" });
  const palette = h("div", { class: "net-list" }), side = h("div", { class: "net-side" }), status = h("div", { class: "net-said" }), below = h("div", { class: "form" });
  const parts = partsOf(app);
  const node = (id) => state.graph.nodes.find((n) => n.id === id), name = (id) => nameOf(node(id), state.graph, parts);
  const changed = () => JSON.stringify(state.graph) !== saved;

  const board = canvas({
    select: (ids, line) => choose(ids, line),
    link: (a, b) => link(a, b),
    move: (spots, ids) => {
      edit(ids.length === 1 ? `${name(ids[0])} moved` : `${plural(ids.length, "block")} moved`, (g) => g.nodes.forEach((n) => Object.assign(n, spots.get(n.id))), `move ${ids.join()}`);
    },
    open: () => side.querySelector(".net-settings :is(input, select, button)")?.focus(),
  });

  // The same blocks as a list, for a small window, large letters or a screen reader. It chooses and marks like the drawing.
  let listed = innerWidth < 640;
  const rows = h("ol", { class: "net-lines", "aria-label": "The blocks in order" });
  const focusOn = (id) => (listed ? rows.querySelector(`[data-id="${CSS.escape(id)}"] button`)?.focus() : board.focus(id));
  function fillList(marks) {
    const active = rows.contains(document.activeElement) ? document.activeElement.closest("li")?.dataset.id : null, gives = sizesOf(found);
    rows.replaceChildren(...inOrder(state.graph).map((one) => {
      const from = before(state.graph, one.id), mark = marks[one.id], reading = parts[one.kind].takes[1] !== 0;
      return h("li", { "data-id": one.id, class: mark?.level ?? "" },
        h("button", { type: "button", class: "text", "aria-pressed": String(picked.has(one.id)), onclick: () => choose([one.id], null) }, name(one.id)), h("span", null, brief(one, state.graph, parts)),
        reading && h("small", null, from.length ? `Reads ${from.map(name).join(" and ")}` : "Reads nothing yet"), gives[one.id] && h("small", null, `Gives on ${gives[one.id]}`), mark && h("small", { class: mark.level === "error" ? "bad" : "warn" }, mark.text));
    }));
    if (active) focusOn(active);
  }
  function turn() {
    listed = !listed;
    layOut();
    tell(listed ? "The blocks are a list now." : "The blocks are a drawing now.");
  }
  function layOut() {
    tools.list.textContent = listed ? "As a drawing" : "As a list";
    for (const one of [board.node, board.hint, board.tools, lower]) one.hidden = listed;
    rows.hidden = !listed;
    tools.arrange.hidden = listed;
    if (!listed) paint();
  }

  // ---- changing the drawing

  /** Every change goes through here, so that each can be taken back. Small steps of one kind, named by `kind`, count as one. */
  function edit(words, change, kind = null) {
    const old = JSON.stringify(state.graph), next = JSON.parse(old);
    const answer = change(next);
    if (answer === false || JSON.stringify(next) === old) return false;
    if (!kind || kind !== lastEdit) past.push(old);
    if (past.length > 200) past.shift();
    lastEdit = kind;
    future.length = 0;
    state.graph = next;
    if (words) tell(`${words}.`);
    redraw();
    return true;
  }
  function travel(from, to, words) {
    if (!from.length) return;
    to.push(JSON.stringify(state.graph));
    state.graph = JSON.parse(from.pop());
    lastEdit = null;
    tell(words);
    redraw();
  }
  const undo = () => travel(past, future, "Taken back."), redo = () => travel(future, past, "Done again.");

  const fresh = (g, kind) => {
    for (let i = 1; ; i += 1) if (!g.nodes.some((n) => n.id === `${kind}_${i}`)) return `${kind}_${i}`;
  };
  const most = (n) => parts[n.kind].takes[1];
  /** Make room in a drawing with places of its own: everything below moves down by a row. */
  const push = (g, y) => {
    for (const n of g.nodes) if (n.y != null && n.y >= y) n.y += STEP_DOWN;
  };
  /** Put a new block on an arrow, after a block, or before the answer. Returns it. */
  function insert(g, made, { on = null, behind = null, spot = null } = {}) {
    const placed = g.nodes.some((n) => n.x != null), at = places(g), kind = parts[made.kind];
    if (made.kind === "output") {
      const loose = g.nodes.filter((n) => n.kind !== "output" && !after(g, n.id).length);
      g.nodes.push(made);
      g.edges.push(...loose.map((n) => [n.id, made.id]));
      return made;
    }
    if (kind.group === "start") {
      g.nodes.unshift(made);
      const join = behind && g.nodes.find((n) => n.id === behind);
      if (join?.kind === "join") g.edges.push([made.id, behind]);
      if (spot && placed) Object.assign(made, spot);
      return made;
    }
    let line = on;
    if (!line && !spot) {
      const end = g.nodes.find((n) => n.kind === "output"), base = behind && g.nodes.find((n) => n.id === behind)?.kind !== "output" ? behind : end && before(g, end.id)[0];
      const next = base ? after(g, base) : [];
      if (base && next.length) { // it stands between that block and all that read it
        const low = Math.min(...next.map((id) => at.get(id).y));
        g.edges = g.edges.map(([a, b]) => (a === base ? [made.id, b] : [a, b]));
        g.edges.push([base, made.id]);
        if (placed) {
          push(g, low);
          Object.assign(made, { x: at.get(base).x, y: low });
        }
      } else if (base) {
        g.edges.push([base, made.id]);
      } else if (end) g.edges.push([made.id, end.id]);
      const place = base ? g.nodes.findIndex((n) => n.id === base) + 1 : g.nodes.length;
      g.nodes.splice(place, 0, made);
      return made;
    }
    if (line) {
      const [a, b] = line;
      g.edges = g.edges.map((e) => (same(e, line) ? [made.id, b] : e));
      g.edges.push([a, made.id]);
      if (placed) {
        const low = at.get(b).y;
        if (low - at.get(a).y < 2 * STEP_DOWN - 10) push(g, low);
        Object.assign(made, { x: at.get(b).x, y: Math.min(low, at.get(a).y + STEP_DOWN) });
      }
      g.nodes.splice(g.nodes.findIndex((n) => n.id === a) + 1, 0, made);
      return made;
    }
    if (!placed) for (const n of g.nodes) Object.assign(n, at.get(n.id)); // it was put somewhere, so places count from now on
    Object.assign(made, spot);
    g.nodes.push(made);
    line = null;
    return made;
  }
  /** Add a block from the list. `own`: one of the saved blocks. */
  function add(kind, own = null, where = {}) {
    const one = picked.size === 1 ? [...picked][0] : null, target = where.edge || where.spot ? { on: where.edge, spot: where.edge ? null : where.spot } : { on: edge, behind: one };
    let made = null;
    edit(null, (g) => {
      made = { id: kind === "output" && !g.nodes.some((n) => n.id === "output") ? "output" : fresh(g, kind), kind, settings: {} };
      if (own) {
        const { key, nodes, edges, name: title, version, about, blocks } = own;
        g.blocks = { ...g.blocks, ...blocks, [key]: { name: title, nodes, edges, version, about } };
        made.block = key;
      }
      insert(g, made, target);
    });
    choose([made.id], null);
    focusOn(made.id);
    const [from, to] = [before(state.graph, made.id), after(state.graph, made.id)];
    tell(`${name(made.id)} added${from.length ? ` after ${from.map(name).join(" and ")}` : ""}${to.length ? `, before ${to.map(name).join(" and ")}` : ""}.`);
  }
  /** An arrow from one block to another. A block that reads one other gives up the one it read before. */
  function link(a, b) {
    const to = node(b);
    if (a === b) return;
    if (most(to) === 0) return void toast(`${name(b)} is a beginning, so no arrow can lead to it.`, true);
    if (node(a).kind === "output") return void toast("Nothing comes after the answer.", true);
    if (downstream(state.graph, b).has(a)) return void toast(`${name(a)} already reads from ${name(b)}, so this arrow would make a circle.`, true);
    if (state.graph.edges.some((e) => same(e, [a, b]))) return void toast("This arrow is there already.");
    const old = most(to) === 1 ? before(state.graph, b) : [];
    edit(`${name(b)} now reads ${name(a)}${old.length ? ` instead of ${old.map(name).join(" and ")}` : ""}`, (g) => {
      g.edges = [...g.edges.filter((e) => !(e[1] === b && old.includes(e[0]))), [a, b]];
    });
  }
  /** Take blocks away and close the gap, or take away an arrow. */
  function remove() {
    if (edge) {
      const gone = edge;
      edit(`The arrow from ${name(gone[0])} to ${name(gone[1])} is removed`, (g) => {
        g.edges = g.edges.filter((e) => !same(e, gone));
      });
      return choose([], null);
    }
    const ids = [...picked];
    if (!ids.length) return undefined;
    const near = before(state.graph, ids[0]).find((id) => !picked.has(id)) ?? after(state.graph, ids.at(-1)).find((id) => !picked.has(id));
    edit(ids.length === 1 ? `${name(ids[0])} is removed` : `${plural(ids.length, "block")} are removed`, (g) => {
      for (const id of ids) {
        const from = before(g, id), to = after(g, id);
        g.edges = g.edges.filter((e) => !e.includes(id));
        if (from.length === 1) for (const next of to) if (!g.edges.some((e) => same(e, [from[0], next]))) g.edges.push([from[0], next]);
        g.nodes = g.nodes.filter((n) => n.id !== id);
      }
      tidy(g);
    });
    choose(near ? [near] : [], null);
    if (near) focusOn(near);
    return undefined;
  }
  /** Definitions of blocks that nothing uses any more go, as `_used` in networks.py does it. */
  const tidy = (g) => {
    const used = new Set(), look = (nodes) => {
      for (const n of nodes) if (n.kind === "custom" && !used.has(n.block) && g.blocks[n.block]) {
        used.add(n.block);
        look(g.blocks[n.block].nodes);
      }
    };
    look(g.nodes);
    g.blocks = Object.fromEntries(Object.entries(g.blocks ?? {}).filter(([key]) => used.has(key)));
  };
  /** The chosen blocks once more, with the arrows between them, behind the last of them or on their own. */
  function paste(source) {
    const made = new Map();
    edit(null, (g) => {
      const spots = places(g), placed = g.nodes.some((n) => n.x != null);
      g.blocks = { ...source.blocks, ...g.blocks };
      for (const one of source.nodes) {
        if (one.kind === "output" && g.nodes.some((n) => n.kind === "output")) continue;
        const { x, y, ...rest } = copy(one), id = one.kind === "output" ? "output" : fresh(g, one.kind);
        made.set(one.id, id);
        g.nodes.push({ ...rest, id, ...(placed ? { x: (x ?? spots.get(one.id)?.x ?? 0) + 40, y: (y ?? spots.get(one.id)?.y ?? 0) + 40 } : {}) });
      }
      for (const [a, b] of source.edges) if (made.has(a) && made.has(b)) g.edges.push([made.get(a), made.get(b)]);
      tidy(g);
      return made.size > 0;
    });
    if (!made.size) return;
    const ids = [...made.values()];
    choose(ids, null);
    focusOn(ids[0]);
    tell(`${plural(ids.length, "copy")} made. Draw an arrow to use ${ids.length === 1 ? "it" : "them"}.`.replace("copys", "copies"));
  }
  const taken = () => ({ nodes: copy(state.graph.nodes.filter((n) => picked.has(n.id))), edges: copy(state.graph.edges.filter((e) => e.every((id) => picked.has(id)))), blocks: copy(state.graph.blocks ?? {}) });
  const set = (id, key, value) => edit(null, (g) => {
    const one = g.nodes.find((n) => n.id === id);
    one.settings = { ...one.settings, [key]: value };
  }, `set ${id}.${key}`);

  /** Do what a problem suggests. */
  async function solve(fix) {
    if (fix.do === "add") return add(fix.kind);
    if (fix.do === "remove") {
      choose([fix.node], null);
      return remove();
    }
    if (fix.do === "before" || fix.do === "join") {
      let made;
      edit(fix.words, (g) => {
        made = { id: fresh(g, fix.do === "join" ? "join" : fix.kind), kind: fix.do === "join" ? "join" : fix.kind, settings: {} };
        const at = places(g), placed = g.nodes.some((n) => n.x != null), low = at.get(fix.node).y;
        g.edges = g.edges.map(([a, b]) => [a, b === fix.node ? made.id : b]);
        g.edges.push([made.id, fix.node]);
        if (placed) {
          push(g, low);
          Object.assign(made, { x: at.get(fix.node).x, y: low });
        }
        g.nodes.splice(g.nodes.findIndex((n) => n.id === fix.node), 0, made);
      });
      return choose([made.id], null);
    }
    if (fix.do === "set") {
      const inner = (fix.step ?? fix.node).split(".").slice(1).map((part) => part.replace(/#\d+$/, ""));
      if (!inner.length) set(fix.node, fix.setting, fix.value);
      else edit(null, (g) => {
        const one = g.nodes.find((n) => n.id === fix.node);
        one.set = { ...one.set, [[...inner, fix.setting].join(".")]: fix.value };
      });
      return tell(`${fix.words}.`);
    }
    const table_ = found.table.table, info = page.view.tables[table_];
    await page.act("prep", { table: table_, prep: { ...info.prep, ...fix.prep }, revision: page.view.revision });
    await page.menu();
    toast(`Saved under "Prepare for models" of ${table_}: ${fix.words.toLowerCase()}.`);
    return check();
  }

  // ---- what the app says about it

  /** Ask for the sizes and problems of the drawing, shortly after the last change. */
  function check() {
    const mine = (asked += 1);
    clearTimeout(waiting);
    waiting = setTimeout(async () => {
      let answer;
      try {
        answer = await page.act("check_network", { graph: state.graph });
      } catch (error) {
        answer = { ready: false, problems: [], error };
      }
      if (mine !== asked) return;
      const first = found?.ready, was = found;
      found = answer;
      if (was && !first && found.ready) tell("The network can be trained.");
      else if (was && first && !found.ready && found.problems[0]) tell(found.problems[0].text);
      findings();
      paint();
      if (!side.matches(":focus-within, :active") && !same(was?.columns, found.columns)) inspect();
      weights();
    }, found ? 200 : 0);
  }
  function findings() {
    if (!found) return status.replaceChildren(h("p", { class: "soft" }, "Looking at the drawing…"));
    if (found.error) {
      const lacks = !page.view.split;
      return status.replaceChildren(lacks ? notice("warn", "The size of each layer depends on the table. Choose what to predict and set test rows aside first. ", h("a", { href: page.address("model") }, "Go there")) : problem(found.error));
    }
    const { problems, weights: total, table: t } = found, errors = problems.filter((p) => p.level === "error"), more = problems.filter((p) => p.level !== "error");
    const line = (p) => h("li", { class: p.level }, h("span", null, p.text), h("span", { class: "row" },
      p.fix && button(p.fix.words, () => solve(p.fix), "", { "data-does": "fix" }), p.node && node(p.node) && button("Show", () => {
        choose([p.node], null);
        focusOn(p.node);
      }, "text", { "aria-label": `Show ${name(p.node)}` })));
    return status.replaceChildren(...[
      h("p", { class: "net-state" }, errors.length ? h("b", { class: "bad" }, "Not ready yet.") : h("b", null, "Ready to train."), !errors.length && ` ${plural(total, "weight")} learn from ${plural(t.rows, "row")} to predict ${t.target}.`),
      errors.length + more.length > 0 && h("ul", { class: "net-problems" }, [...errors, ...more.slice(0, 2)].map(line)),
      more.length > 2 && fold(`${more.length - 2} more to think about`, h("ul", { class: "net-problems" }, more.slice(2).map(line))),
    ].filter(Boolean));
  }
  /** Where the weights are: as bars, and step by step. */
  function weights() {
    if (!found?.ready) return below.replaceChildren();
    const by = new Map(), title = "Weights by block";
    for (const l of found.layers) by.set(l.node, (by.get(l.node) ?? 0) + l.weights);
    const rows = [...by].filter(([id, n]) => n > 0 && node(id)).map(([id, count]) => ({ block: name(id), weights: count, share: count / found.weights }));
    return below.replaceChildren(section("Layers and weights", null, h("p", null, "A weight is a number that the network learns. Many weights learn more, but also learn few rows by heart."), h("div", { class: "pair" },
      h("div", { class: "form" }, h("h3", null, title), chart({ title, svg: bars(title, rows.map((r) => ({ label: r.block, value: r.weights, tip: `${num(r.weights)} weights\n${(100 * r.share).toFixed(0)}% of all` })), { format: (v) => num(v) }), data: { columns: [{ key: "block", label: "Block" }, { key: "weights", label: "Weights", num: true }], rows }, note: `${num(found.weights)} in total.`, keep: null })),
      h("div", { class: "form" }, h("h3", null, "Step by step"), layerTable(found.layers, state.graph, parts))),
    fold("As PyTorch code", codePart())));
  }
  function codePart() {
    const text = h("pre", { class: "net-code", tabindex: 0, "aria-label": "PyTorch code" }, "…"), box = h("div", { class: "form" }, h("p", null, "The same network as a Python module, to read or to use elsewhere."), text, h("div", { class: "row" }, button("Copy", () => copyText(text.textContent))));
    let begun = false;
    new IntersectionObserver(async ([seen], eye) => {
      if (!seen.isIntersecting || begun) return;
      begun = true;
      eye.disconnect();
      try {
        text.textContent = (await page.act("network_code", { graph: state.graph })).code;
      } catch (error) {
        text.textContent = error.message;
      }
    }).observe(text);
    return box;
  }

  // ---- the settings of what is chosen

  function choose(ids, line) {
    picked = new Set(ids);
    edge = line ?? null;
    lastEdit = null;
    paint();
    inspect();
  }
  const inspect = () => {
    const place = side.scrollTop, open = [...side.querySelectorAll("details[open] > summary")].map((n) => n.textContent);
    side.replaceChildren(...[edge ? ofEdge() : picked.size === 1 ? ofBlock(node([...picked][0])) : picked.size ? ofSeveral() : ofNothing()].flat().filter(Boolean));
    for (const n of side.querySelectorAll("summary")) if (open.includes(n.textContent)) n.parentElement.open = true;
    side.scrollTop = place;
  };
  const ofNothing = () => [h("h2", null, "Nothing chosen"), h("p", null, "Click a block to change its settings, or a block at the left to add it. Drag from the dot below a block to draw an arrow."),
    fold("Keys", h("dl", { class: "facts" }, [["Arrow keys", "go from block to block"], ["Shift and arrows", "take several"], ["Enter", "to the settings"], ["C", "begin an arrow, then choose where it goes"], ["Delete", "remove, and close the gap"], ["Alt and arrows", "move the block"], ["Ctrl+Z, Ctrl+Y", "take back, do again"], ["Ctrl+C, Ctrl+V", "copy"], ["Ctrl+D", "copy at once"], ["Ctrl+G", "make one block of several"], ["Ctrl+S", "save the network"], ["Shift and drag", "a frame around several"], ["Escape", "from the settings back to the block"], ["+ and −, Ctrl and wheel", "larger, smaller"]].map(([k, v]) => [h("dt", null, k), h("dd", null, v)])))];
  const ofEdge = () => [h("h2", null, "Arrow"), h("p", null, `${name(edge[1])} reads what ${name(edge[0])} gives on${sizesOf(found)[edge[0]] ? `: ${sizesOf(found)[edge[0]]}` : ""}.`), h("p", null, "Click a block at the left to put it here."), h("div", { class: "row" }, button("Remove the arrow", remove))];
  const ofSeveral = () => [h("h2", null, `${plural(picked.size, "block")} chosen`), list([...picked].map(name)),
    h("div", { class: "form" }, button("Make one block…", makeBlock, "", { "data-does": "make" }), h("small", null, "It takes their place here, and you can use it again in every network."), h("div", { class: "row" }, button("Copy", duplicate), button("Remove", remove)))];

  function ofBlock(one) {
    const kind = parts[one.kind], title = input(one.label ?? "", { placeholder: nameOf({ ...one, label: "" }, state.graph, parts), maxlength: 60 }), mine = one.kind === "custom" && state.graph.blocks[one.block];
    title.addEventListener("change", () => edit(null, (g) => {
      const it = g.nodes.find((n) => n.id === one.id);
      title.value.trim() ? (it.label = title.value.trim()) : delete it.label;
    }));
    const [main, more] = settingsOf(one.kind, (key, rule) => one.settings?.[key] ?? rule.standard, (key, value) => set(one.id, key, value));
    const size = (found?.layers ?? []).filter((l) => l.node === one.id), marks = (found?.problems ?? []).filter((p) => p.node === one.id);
    return [
      h("h2", null, name(one.id)),
      marks.map((p) => h("p", { class: p.level === "error" ? "bad" : "warn" }, p.text)),
      h("p", null, mine?.about || kind.about),
      h("div", { class: "form net-settings" }, main, kind.takes[1] !== 0 && reads(one), mine && ofOwn(one, mine), more),
      size.length > 0 && h("small", null, `Gives on ${size.at(-1).out}. ${plural(size.reduce((sum, l) => sum + l.weights, 0), "weight")}.`),
      fold("Name on the drawing", field("Name", title, "Leave it empty for the usual one.")),
      h("div", { class: "row" }, one.kind !== "output" && button("Copy", duplicate), button("Remove", remove), one.kind !== "output" && kind.group !== "start" && button("Keep as a block…", makeBlock, "text")),
    ];
  }
  /** The settings of a block: the main ones in sight, the others folded. One that depends on another comes and goes with it. */
  function settingsOf(kind, valueOf, use, usualOf = (key, rule) => rule.standard) {
    const rules = Object.entries(parts[kind].settings).filter(([key, rule]) => valueOf(key, rule) !== undefined), now = Object.fromEntries(rules.map(([key, rule]) => [key, valueOf(key, rule)]));
    const rows = rules.map(([key, rule]) => {
      const usual = usualOf(key, rule), spot = h("div"), back = h("div", { class: "net-usual" }), row = h("div", null, spot, back);
      const take = (value) => {
        now[key] = value;
        show();
        use(key, value);
      };
      const fill = () => spot.replaceChildren(setting(key, rule, now[key], take, kind));
      // While typing, not when the field is left: the line would push away what is being clicked.
      spot.addEventListener("input", (e) => e.target.type === "number" && mark(Number(e.target.value)));
      const reset = () => {
        now[key] = usual;
        fill();
        spot.querySelector("input, select")?.focus(); // before the button goes, or the pane is drawn anew without a focus
        take(usual);
        tell("The usual value is back.");
      };
      const mark = (value) => back.replaceChildren(...(same(value, usual) || rule.columns ? [] : [h("small", null, `Changed. Usual: ${wordOf(rule, usual, key)}`), button("Use the usual value", reset, "text", { "aria-label": `Use the usual value of ${labelOf(kind, key)}` })]));
      fill();
      return { rule, node: row, changed: () => !same(now[key], usual), mark: () => mark(now[key]) };
    });
    const show = () => rows.forEach((r) => {
      r.node.hidden = !counts(r.rule, now);
      r.mark();
    });
    show();
    const more = rows.filter((r) => r.rule.more), folded = more.length > 0 && fold("More settings", more.map((r) => r.node));
    if (folded) folded.open = more.some((r) => r.changed());
    return [rows.filter((r) => !r.rule.more).map((r) => r.node), folded];
  }
  /** What a setting does, and its name in PyTorch. */
  function hintOf(kind, key) {
    const what = key === "size" ? (kind === "embedding" ? "0: from the number of labels." : kind === "per_step" ? "How many numbers each period gets." : "How long the line of each column is.") : key === "penalty" && kind === "embedding" ? "0: none, the usual. 1: as in other blocks. Known as weight decay." : key === "units" && ["recurrent", "window"].includes(kind) ? "How many numbers it gives on for each line." : FIELD_HINTS[key];
    const theirs = key === "size" && kind === "per_step" ? null : key === "units" ? { recurrent: "hidden_size", window: "out_channels" }[kind] ?? IN_PYTORCH[key] : IN_PYTORCH[key];
    return [what, theirs && `In PyTorch: ${theirs}.`].filter(Boolean).join(" ") || undefined;
  }
  /** One setting as a field. What is typed counts when the field is left, or at once for a choice. */
  function setting(key, rule, value, use, kind) {
    const label = labelOf(kind, key);
    if (rule.columns) return columnsField(value, use, kind);
    if (rule.choices) return field(label, choiceOf(rule, value, use, key), hintOf(kind, key));
    const box = input(value, { type: "number", min: rule.low, max: rule.high, step: rule.whole ? 1 : rule.high > 1 || rule.standard % 0.05 ? "any" : 0.05 }), wrong_ = h("small", { class: "bad", role: "alert" });
    const base = { penalty: 0.01, speed: 0.001 }[key], effect = h("small"), work = () => (effect.textContent = base === undefined ? "" : `With the usual training: ${num(Number(box.value))} × ${base} = ${Number((Number(box.value) * base).toPrecision(3))}.`);
    work();
    box.addEventListener("input", work);
    box.addEventListener("change", () => {
      const v = Number(box.value), bad = box.value.trim() === "" || Number.isNaN(v) || v < rule.low || v > rule.high || (rule.whole && !Number.isInteger(v));
      wrong_.textContent = bad ? `Use a ${rule.whole ? "whole " : ""}number from ${num(rule.low)} to ${num(rule.high)}.` : "";
      box.setAttribute("aria-invalid", String(bad));
      if (!bad) use(v);
    });
    return h("div", null, field(label, box, hintOf(kind, key)), base !== undefined && effect, wrong_);
  }
  function columnsField(value, use, kind) {
    const all = (found?.columns ?? []).map((c) => c.name), names = [...new Set(all)], own = Array.isArray(value), spot = h("div");
    const pick = () => {
      const picker = columnPicker("Which columns", [...new Set([...names, ...(own ? value : [])])], own ? value : []);
      picker.addEventListener("change", () => picker.chosen.length && use(picker.chosen));
      spot.replaceChildren(picker);
    };
    if (own) pick();
    return h("div", { class: "form" }, field("Columns", select([["all", kind === "readings" ? "All that belong to a series" : "All of them"], ...(kind === "readings" ? [] : [["numbers", "Only numbers"], ["labels", "Only labels"]]), ["own", "Choose…"]], own ? "own" : value, (v) => {
      spot.replaceChildren();
      v === "own" ? pick() : use(v);
    })), spot);
  }
  /** Where a block gets its numbers from: the arrows, for people who do not draw them. */
  function reads(one) {
    const later = downstream(state.graph, one.id), from = before(state.graph, one.id), can = state.graph.nodes.filter((n) => n.id !== one.id && n.kind !== "output" && !later.has(n.id));
    if (most(one) === 1) return field("Reads from", select([["", "Nothing yet"], ...can.map((n) => [n.id, name(n.id)])], from[0] ?? "", (id) => (id ? link(id, one.id) : edit(`${name(one.id)} reads nothing now`, (g) => {
      g.edges = g.edges.filter((e) => e[1] !== one.id);
    }))));
    const boxes = checks("Reads from", can.map((n) => [n.id, name(n.id)]), from);
    boxes.addEventListener("change", () => edit(`${name(one.id)} reads ${boxes.chosen.map(name).join(" and ") || "nothing"}`, (g) => {
      g.edges = [...g.edges.filter((e) => e[1] !== one.id), ...boxes.chosen.map((id) => [id, one.id])];
    }));
    return boxes;
  }
  /** What is special about a block that holds others. */
  function ofOwn(one, mine) {
    const newer = known?.blocks.find((b) => b.name === mine.name), behind = newer && newer.key !== one.block, change = (at, value) => edit(null, (g) => {
      const it = g.nodes.find((n) => n.id === one.id);
      it.set = { ...it.set, [at]: value };
    }, `set ${one.id}.${at}`);
    const inside = mine.nodes.filter((n) => Object.keys(parts[n.kind].settings).length).map((n) => h("div", { class: "form" }, h("h4", null, nameOf(n, state.graph, parts)), settingsOf(n.kind, (key, rule) => (rule.columns ? undefined : one.set?.[`${n.id}.${key}`] ?? n.settings?.[key] ?? rule.standard), (key, v) => change(`${n.id}.${key}`, v), (key, rule) => n.settings?.[key] ?? rule.standard)));
    return [
      picture({ ...mine, blocks: state.graph.blocks }, parts, { height: 260, label: mine.name }),
      fold("Settings inside", h("p", null, "They count for this place only."), inside, Object.keys(one.set ?? {}).length > 0 && button("As it was saved", () => edit("The settings inside are as they were saved", (g) => {
        delete g.nodes.find((n) => n.id === one.id).set;
      }) && inspect(), "text")),
      behind && notice("warn", `${newer.built_in || newer.version >= mine.version ? "The saved block is different from this one." : "This one is newer than the saved block."} `, button("Use the saved one", async () => {
        const made = await page.act("renew_block", { graph: state.graph, node: one.id });
        edit(`${mine.name} is version ${made.version} now`, (g) => Object.assign(g, made.graph));
        inspect();
      })),
      h("div", { class: "row" }, button("Open it here", async () => {
        const made = await page.act("open_block", { graph: state.graph, node: one.id });
        edit(`${mine.name} is ${plural(made.nodes.length, "block")} now`, (g) => {
          Object.assign(g, made.graph);
          if (g.nodes.some((n) => n.x != null)) for (const n of g.nodes) for (const k of ["x", "y"]) delete n[k];
        });
        choose(made.nodes, null);
        focusOn(made.nodes[0]);
      }), h("small", null, "Puts the blocks inside in its place, to change them.")),
    ];
  }
  function duplicate() {
    paste(taken());
  }
  function makeBlock() {
    const ids = [...picked], one = ids.length === 1 && node(ids[0]), title = input(one?.kind === "custom" ? state.graph.blocks[one.block].name : "", { required: true, maxlength: 60 }), about = h("textarea", { rows: 2, maxlength: 300 });
    const mine = new Map((known?.blocks ?? []).filter((b) => !b.built_in).map((b) => [b.name.toLowerCase(), b])), again = h("small", { role: "status" });
    title.addEventListener("input", () => (again.textContent = mine.has(title.value.trim().toLowerCase()) ? `This becomes version ${mine.get(title.value.trim().toLowerCase()).version + 1} of ${title.value.trim()}. Networks keep the version they have.` : ""));
    const { close } = dialog("Make one block", form("Save block", async () => {
      const made = await page.act("make_block", { graph: state.graph, nodes: ids, name: title.value.trim(), about: about.value.trim() });
      known = await page.act("networks", {});
      close();
      edit(null, (g) => Object.assign(g, made.graph));
      fillPalette();
      choose([made.node], null);
      focusOn(made.node);
      toast(`${made.block.name} is saved. It is in the list at the left, in every project on this computer.`);
    }, h("p", null, `${ids.map(name).join(", ")} become one block. You can open it again at any time.`), field("Name", title), again, field("What it is good for", about)), [closer("Cancel")]);
  }

  // ---- around the canvas

  function paint() {
    const marks = {};
    for (const p of found?.problems ?? []) if (p.node && !(marks[p.node]?.level === "error")) marks[p.node] = p;
    board.draw({ graph: state.graph, parts, sizes: sizesOf(found), marks, selected: picked, edge });
    fillList(marks);
    const several = [...picked].filter((id) => node(id));
    tools.undo.disabled = !past.length;
    tools.redo.disabled = !future.length;
    tools.make.disabled = !several.length;
    tools.arrange.disabled = !state.graph.nodes.some((n) => n.x != null);
    title_();
  }
  function redraw() {
    picked = new Set([...picked].filter((id) => node(id)));
    if (edge && !state.graph.edges.some((e) => same(e, edge))) edge = null;
    paint();
    // A press in the pane first ends what was typed there. Drawn anew at that moment, the pane would miss the click.
    if (!side.matches(":focus-within, :active")) inspect();
    else if (picked.size === 1) side.querySelector("h2").textContent = name([...picked][0]);
    check();
  }
  function title_() {
    heading.replaceChildren(state.name ?? "New network", ...(changed() || !state.name ? [" ", h("small", { class: "net-unsaved" }, state.name ? "changes not saved" : "not saved")] : []));
  }
  const tools = {
    undo: button("Undo", undo, "", { title: "Ctrl+Z" }), redo: button("Redo", redo, "", { title: "Ctrl+Y" }),
    arrange: button("Arrange", () => {
      edit("The blocks are arranged", (g) => g.nodes.forEach((n) => ["x", "y"].forEach((k) => delete n[k])));
      board.fit(0.7);
    }, "", { title: "Put all blocks in rows again" }),
    make: button("Make one block…", makeBlock, "", { title: "Ctrl+G" }),
    list: button("As a list", () => turn(), "", { "data-does": "list" }),
  };
  function fillPalette() {
    const one = (label, hint, act, carry) => h("li", null, h("button", { type: "button", class: "net-part", onclick: act, onpointerdown: (e) => carry(e) }, h("b", null, label), h("small", null, hint)));
    const put = (kind, own, label) => (where = {}) => add(kind, own, where), has = state.graph.nodes.some((n) => n.kind === "output");
    const own = (known?.blocks ?? []).map((b) => one(b.name, b.built_in ? `${b.parts} blocks in one` : `your own, ${plural(b.parts, "block")}`, () => add("custom", b), (e) => board.carry(e, b.name, put("custom", b))));
    const groups = GROUPS.map(([group, words]) => [words, group === "own" ? own : Object.entries(parts).filter(([key, p]) => p.group === group && !(key === "output" && has)).map(([key, p]) => one(p.label, HINTS[key], () => add(key), (e) => board.carry(e, p.label, put(key))))]);
    palette.replaceChildren(h("h2", null, "Blocks"), h("p", null, h("small", null, "Click to add one after the chosen block, or drag it onto an arrow.")), ...groups.filter(([, items]) => items.length).map(([words, items]) => [h("h3", null, words), h("ul", { "aria-label": words }, items)]).flat());
  }
  async function save(ask = false) {
    if (state.name && !ask) return keep(state.name, "");
    return new Promise((done) => {
      const title = input(state.name ?? "", { required: true, maxlength: 60 }), note = input("", { maxlength: 300 });
      let made = null;
      const { box, close } = dialog(state.name ? "Save under a name" : "Save the network", form("Save", async () => {
        made = await keep(title.value.trim(), note.value.trim());
        close();
      }, field("Name", title), field("What is new", note, "You find it beside the version. You can leave it empty.")), [closer("Cancel")]);
      box.addEventListener("close", () => done(made));
    });
  }
  async function keep(name_, note) {
    const made = await page.act("save_network", { name: name_, graph: state.graph, note }), before_ = state.key;
    Object.assign(state, { name: made.name, version: made.version, versions: made.versions, key: draftKey(page, made.name) });
    saved = JSON.stringify(state.graph);
    drafts.delete(before_);
    drafts.set(state.key, me);
    toast(made.unchanged ? `${made.name} is saved already, as version ${made.version}.` : `${made.name} is saved as version ${made.version}.`);
    const at = page.address("model", { view: "network", name: made.name });
    if (location.hash !== at) history.replaceState(history.state, "", at);
    page.query = { view: "network", name: made.name };
    fillActions();
    title_();
    return made;
  }
  async function train() {
    if (found && !found.ready && !found.error) return toast("Solve what is listed below the drawing first.", true);
    if ((changed() || !state.name) && !(await save())) return undefined;
    return page.go("model", { network: `${state.name}@${state.version}` });
  }
  const version = async (wanted) => {
    const old = await page.act("get_network", { network: `${state.name}@${wanted}` });
    if (edit(`Version ${wanted} is on the canvas`, (g) => {
      for (const k of Object.keys(g)) delete g[k];
      Object.assign(g, old.graph);
    })) toast(`Version ${wanted} is on the canvas. Undo brings back what was there. Saving makes it the newest version.`);
  };
  function fillActions() {
    actions.replaceChildren(...[
      state.versions.length > 1 && h("label", { class: "beside" }, "Version", select(state.versions.toReversed().map((v) => [String(v), v === state.versions.at(-1) ? `${v}, the newest` : String(v)]), String(state.version), (v) => version(Number(v)))),
      h("a", { href: page.address("model", { view: "network" }) }, "All networks"),
      state.name && button("Save under a name…", () => save(true)),
      button("Save", () => save(), "", { title: "Ctrl+S", "data-does": "save" }), button("Train it", train, "main", { "data-does": "train" }),
    ].filter(Boolean));
  }

  let page = app;
  const high = (size) => (size ? root.style.setProperty("--tall", `${size}px`) : root.style.removeProperty("--tall"));
  const lower = lowerEdge("the drawing", { name: () => "drawing", now: () => board.node.offsetHeight, least: () => 260, most: () => Math.max(260, highest()), set: high });
  const root = h("div", { class: "form", onkeydown: (e) => {
    const ctrl = (e.ctrlKey || e.metaKey) && !e.altKey, key = e.key.toLowerCase(), typing = e.target.matches("input, select, textarea");
    if (key === "escape" && side.contains(e.target) && picked.size) {
      e.preventDefault();
      return focusOn([...picked][0]);
    }
    const act = ctrl && key === "s" ? save : typing ? null : ctrl && key === "z" ? (e.shiftKey ? redo : undo) : ctrl && key === "y" ? redo : !(board.node.contains(e.target) || rows.contains(e.target)) ? null
      : ctrl && key === "a" ? () => choose(state.graph.nodes.map((n) => n.id), null) : ctrl && key === "d" ? duplicate : ctrl && key === "g" ? () => picked.size && makeBlock()
      : ctrl && key === "c" && !getSelection().toString() ? () => { clip = taken(); tell(`${plural(clip.nodes.length, "block")} copied.`); } : ctrl && key === "v" ? () => clip && paste(clip)
      : !ctrl && (key === "delete" || key === "backspace") ? remove : null;
    if (!act) return;
    e.preventDefault();
    Promise.resolve(act()).catch((error) => toast(error.message, true));
  } }, h("div", { class: "net-builder", "data-whole": "true" }, palette, paneEdge("Width of the blocks", "blocks", { pane: () => palette, least: 150, usual: 196, most: () => Math.max(150, Math.min(400, Math.floor(root.clientWidth * 0.4 - (room(930).matches ? 157 : 0)))) }),
    paneEdge("Width of the settings", "block", { pane: () => side, least: 240, usual: 286, most: () => Math.max(240, Math.min(560, Math.floor(root.clientWidth * 0.6 - 236))), turned: true }),
    h("div", { class: "net-middle" }, h("div", { class: "net-tools" }, h("div", { class: "row" }, tools.undo, tools.redo, tools.make, tools.arrange, tools.list, fullScreen()), board.tools), board.hint, board.node, rows, lower, status), side), below);

  high(heightOf("drawing"));
  layOut();
  const me = {
    state, node: root, heading, actions, changed, version,
    /** The page is opened, perhaps again: use what the app knows now. */
    shown(now, all) {
      page = now;
      known = all;
      fillPalette();
      fillActions();
      paint();
      inspect();
      findings();
      check();
    },
  };
  return me;
}

/** The steps of a network, from the columns to the answer. */
function layerTable(layers, graph, parts) {
  const words = (l) => {
    const one = graph.nodes.find((n) => n.id === l.node), title = one ? nameOf(one, graph, parts) : l.node, inside = l.step.split(".").slice(1).join(", ");
    return inside && one?.kind === "custom" ? [title, h("small", { class: "differs" }, `${parts[l.kind].label}${/#(\d+)/.test(l.step) ? `, round ${l.step.match(/#(\d+)/)[1]}` : ""}`)] : title;
  };
  return table([{ key: "node", label: "Block", head: true, render: words }, { key: "in", label: "Comes in", render: (l) => l.in || "–" }, { key: "out", label: "Goes out" }, { key: "weights", label: "Weights", num: true }], layers, { label: "Layers" });
}

/** What differs between the drawing of `run` and an earlier one, in words. */
export function drawingDiffers(app, graph, { settings, gone, arrows, before, ...found }) {
  const parts = partsOf(app), names = (ids, of) => ids.map((id) => nameOf(of.nodes.find((n) => n.id === id), of, parts)).join(", ");
  const shown = (v) => (typeof v === "string" ? (VALUES[v] ?? v).split(",")[0] : String(v)), few = settings.slice(0, 4);
  return [
    ...few.map((s) => `${networkSetting(app, graph, s.setting)} ${shown(s.now)} instead of ${shown(s.before)}`), settings.length > 4 && `${settings.length - 4} more settings`,
    found.new.length > 0 && `with ${names(found.new, graph)}`, gone.length > 0 && `without ${names(gone, before)}`, arrows && !found.new.length && !gone.length && "other arrows",
  ].filter(Boolean);
}

/** Where each column was cut, in its own units. */
function rangeTable(ranges) {
  const strip = (edges) => {
    const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg"), wide = edges.at(-1) - edges[0] || 1;
    for (const [k, v] of Object.entries({ viewBox: "0 0 200 16", width: 200, height: 16, class: "net-cuts", "aria-hidden": "true" })) svg.setAttribute(k, v);
    for (const edge of edges) {
      const line = document.createElementNS(NS, "line"), x = 1 + 198 * ((edge - edges[0]) / wide);
      for (const [k, v] of Object.entries({ x1: x, x2: x, y1: 1, y2: 15 })) line.setAttribute(k, v);
      svg.append(line);
    }
    return svg;
  };
  return [table([
    { key: "name", label: "Column", head: true }, { key: "count", label: "Ranges", num: true }, { key: "low", label: "From", num: true }, { key: "cuts", label: "Cuts", render: (r) => h("span", { title: r.edges.map((v) => num(v)).join(", ") }, strip(r.edges)) }, { key: "high", label: "To", num: true },
  ], Object.entries(ranges).map(([name, edges]) => ({ name, edges, count: edges.length - 1, low: edges[0], high: edges.at(-1) })), { label: "Ranges of the numbers" }), h("small", null, "Each range holds about as many training rows. A column with fewer different values gets fewer ranges. Beyond the ends, the network goes on in a straight line.")];
}

/** The loss of a run, with the setting that belongs to it. */
const lossWords = ({ loss, level, extreme_from: extreme, focus, share }) => `${lossName(loss)}${level != null ? ` at the ${num(100 * level)}% level` : extreme != null ? `, extreme from ${num(extreme)} usual spreads` : share != null ? ` for ${num(100 * share)}% of the rows` : focus != null ? ` with a focus of ${num(focus)}` : ""}`;
const idleWords = ({ idle, units }) => `${num(idle)} of ${plural(units, "unit")} always give 0`;
/** A step of a network in words, also one inside a block. */
function stepName({ step, node, kind }, graph, parts) {
  const one = graph.nodes.find((n) => n.id === node), inside = step.split(".").slice(1).at(-1), round = step.match(/#(\d+)/)?.[1];
  return [one ? nameOf(one, graph, parts) : node, inside && nameOf({ id: inside.replace(/#\d+$/, ""), kind }, graph, parts), round && `round ${round}`].filter(Boolean).join(", ");
}
/** What each line of an Attention takes from the others, for one head or on average. */
function looksPart(app, run, { looks, rows }, keep) {
  const { graph } = run.network, parts = partsOf(app), spot = h("div"), average = (heads) => heads[0].map((line, i) => line.map((_, j) => heads.reduce((sum, one) => sum + one[i][j], 0) / heads.length));
  const which = select(looks.map((one, i) => [String(i), stepName(one, graph, parts)]), "0", () => draw(true)), head = select([], "", () => draw(false));
  const draw = (fresh) => {
    const one = looks[Number(which.value)], names = one.lines ?? one.heads[0].map((_, i) => `Line ${i + 1}`);
    if (fresh) head.replaceChildren(h("option", { value: "all" }, "Average of all"), ...one.heads.map((_, i) => h("option", { value: String(i) }, `Head ${i + 1}`)));
    const values = head.value === "all" ? average(one.heads) : one.heads[Number(head.value)], title = "Which lines look at which", most = Math.max(...values.flat());
    const text = `Read a row from left to right: how much this line takes from each of the others. A row adds up to 100%. ${head.value === "all" ? "Average of all heads" : head.selectedOptions[0].text}, over ${plural(rows, "training row")}. It shows where the network looks, and is no proof that a column causes the outcome.`;
    spot.replaceChildren(chart({ title, keep: keep?.(title, text), note: text,
      svg: heatmap(title, { rows: names, columns: names, values, row_tree: [], column_tree: [] }, { limit: most, lowest: 0, digits: 2, scaleLabel: "share taken", named: ["Looks", "At"], tip: (i, j) => `${names[i]} takes ${num(100 * values[i][j], 3)}%\nfrom ${names[j]}` }),
      data: { columns: [{ key: "line", label: "Looks", head: true }, ...names.map((n, j) => ({ key: `c${j}`, label: n, num: true }))], rows: names.map((n, i) => ({ line: n, ...Object.fromEntries(values[i].map((v, j) => [`c${j}`, v])) })) } }));
  };
  draw(true);
  return fold("What Attention looks at", h("div", { class: "row" }, looks.length > 1 && field("Attention", which), field("Head", head)), spot);
}
/** The network that a run learned with. */
export function networkSection(app, run, keep) {
  const { name, graph, weights, layers, inside } = run.network, parts = partsOf(app), [plain, version] = name.split("@"), idle = inside?.idle ?? [], many = idle.filter((one) => 2 * one.idle >= one.units);
  return h("div", { class: "form" }, h("div", { class: "row" }, h("h3", null, `The network: ${plain}, version ${version}`), button("Open this drawing", async () => {
    const { networks } = await app.act("networks", {});
    if (!networks.some((n) => n.name === plain)) await app.act("save_network", { name: plain, graph, note: `From run ${run.id}` });
    app.go("model", { view: "network", name: plain, ...(networks.some((n) => n.name === plain && n.versions.includes(Number(version)) && n.version !== Number(version)) ? { version } : {}) });
  }, "text")), h("p", null, `${num(weights)} weights. The drawing is kept with the run, so it stays as it was when the network learned.`),
  run.network.loss && h("p", null, `It learned with this loss: ${lossWords(run.network.loss)}.${run.network.members > 1 ? ` Its answer is the average of ${run.network.members} members.` : ""}`),
  run.network.ranges && fold(`Ranges of the numbers, ${plural(Object.keys(run.network.ranges).length, "column")}`, rangeTable(run.network.ranges)),
  picture(graph, parts, { height: 420, label: plain, sizes: Object.fromEntries(layers.map((l) => [l.node, l.out])), marks: Object.fromEntries(many.map((one) => [one.node, idleWords(one)])) }),
  idle.length > 0 && h("small", null, `${idle.map((one) => `${stepName(one, graph, parts)}: ${idleWords(one)}`).join(". ")}. That was so for each of ${plural(inside.rows, "training row")}. Nothing is learned through such a unit any more.${many.length ? " Smaller steps or Leaky ReLU keep more of them alive." : " A few are normal."}`),
  inside?.looks.length > 0 && looksPart(app, run, inside, keep), fold(`Step by step, ${plural(layers.length, "step")}`, layerTable(layers, graph, parts)));
}

/** A setting of a network in words, such as "dense_1.units". */
export function networkSetting(app, graph, key) {
  if (TRAINING[key]) return TRAINING[key];
  if (key === "network") return "Network";
  const [id, ...rest] = key.split("."), one = graph?.nodes.find((n) => n.id === id);
  if (!one) return key;
  const parts = partsOf(app), front = nameOf(one, graph, parts), last = rest.at(-1);
  if (rest.length === 1) return `${front}: ${(FIELDS[last] ?? last).toLowerCase()}`;
  const inner = graph.blocks?.[one.block]?.nodes.find((n) => n.id === rest[0]);
  return `${front}, ${inner ? nameOf(inner, graph, parts) : rest[0]}: ${(FIELDS[last] ?? last).toLowerCase()}`;
}

/**
 * The part of a new run for a network of one's own: which drawing, whether it is ready, its settings, and what to search.
 * `own` are the fields of the training settings, `now()` gives {features, prep, log_target} as the form has them.
 * Forecasts are not compared while they are trained (`compares`).
 */
export function networkPart(app, { own, tip, stops, old, advised, wanted, task, now, changed, solve, compares = true }) {
  const spot = h("div", { class: "form" }, h("small", null, "Looking for your networks…")), params = old?.spec.model === "custom_network" ? { ...old.spec.params, ...advised?.change } : {};
  let read = () => { throw new Error("Draw a network first."); }, ask = () => {}, opened = false;
  // What a network is compared with. A run that was trained in the same way before is used again.
  const tree = checkbox(true), again = checkbox(true), before = checkbox(!old), againWords = h("span"), beforeWords = h("span"), latestRun = tick(againWords, again), earlier = tick(beforeWords, before);
  /** The run that the settings come from: what is changed next is compared with it. */
  const from = (id) => {
    latestRun.hidden = !id;
    again.value = id ?? "";
    againWords.textContent = `Run ${id}, which these settings come from`;
  };
  from(old?.id);
  const compared = () => ({ beside: [tree.checked && "tree", !latestRun.hidden && again.checked && again.value, !earlier.hidden && before.checked && before.value].filter(Boolean) });
  const compareWith = h("fieldset", null, h("legend", null, "Compare with"), tick("A boosted tree with its usual settings", tree), latestRun, earlier,
    h("small", null, "On the same rows and folds. What has not been trained yet comes first, so the first time takes longer."));
  const link = (query, words) => h("a", { href: app.address("model", { view: "network", ...query }) }, words);
  (async () => {
    const { networks, pytorch } = await app.act("networks", {}), sound = networks.filter((n) => !n.damaged);
    if (!sound.length) return spot.replaceChildren(empty("Draw a network first", h("p", null, "Begin with a ready-made one, and change it as you like. ", link({}, "Open the builder"))));
    const [asked, askedVersion] = (wanted ?? "").split("@"), first = [asked, params.network?.split("@")[0]].find((n) => sound.some((s) => s.name === n)) ?? sound.toSorted((a, b) => (a.created < b.created ? 1 : -1))[0].name;
    const which = select(sound.map((n) => [n.name, n.name]), first, () => ask()), version = select([], ""), state = h("div", { class: "form" }), edit = h("a", { href: "#" }, "Open the drawing");
    const settings = h("div", { class: "form" });
    let mine = 0, latest = null;
    const [plan, rounds] = ["schedule", "max_epochs"].map((key) => own.fields[key]?.querySelector("input, select"));
    plan?.addEventListener("change", () => { // every round of a falling plan is learned, so it needs fewer of them
      if (plan.value === "falling" && rounds?.value === "200") rounds.value = "50";
      else if (plan.value !== "falling" && rounds?.value === "50") rounds.value = "200";
    });
    const ref = () => `${which.value}@${version.value}`;
    which.addEventListener("change", () => versions(null));
    version.addEventListener("change", () => ask());
    const versions = (wish) => {
      const all = sound.find((n) => n.name === which.value).versions.toReversed();
      version.replaceChildren(...all.map((v, i) => h("option", { value: v }, i ? String(v) : `${v}, the newest`)));
      version.value = String(wish && all.includes(wish) ? wish : all[0]);
      edit.href = app.address("model", { view: "network", name: which.value, ...(version.value === String(all[0]) ? {} : { version: version.value }) });
      versionField.hidden = all.length < 2;
      previous();
    };
    const previous = () => {
      const all = sound.find((n) => n.name === which.value).versions, last = all.filter((v) => v < Number(version.value)).at(-1);
      earlier.hidden = !last;
      before.value = `${which.value}@${last}`;
      beforeWords.textContent = `Version ${last}, the one before, as it was drawn`;
    };
    version.addEventListener("change", previous);
    const versionField = field("Version", version);
    versions(asked ? Number(askedVersion) : params.network?.startsWith(`${first}@`) ? Number(params.network.split("@")[1]) : null);
    ask = async () => {
      const turn = (mine += 1), form_ = now();
      state.replaceChildren(h("small", { role: "status" }, "Checking the network against the table…"));
      let answer, graph;
      try {
        [answer, { graph }] = await Promise.all([app.act("check_network", { network: ref(), places: true, ...form_ }), app.act("get_network", { network: ref() })]);
      } catch (error) {
        if (turn === mine) state.replaceChildren(problem(error));
        return;
      }
      if (turn !== mine) return;
      const parts = partsOf(app), { problems } = answer, tail = answer.table.log_target;
      state.replaceChildren(...[
        fold(`Show ${which.value}`, picture(graph, parts, { height: 300, label: which.value, sizes: sizesOf(answer) })),
        h("small", null, answer.ready ? `${plural(answer.weights, "weight")} learn from ${plural(answer.table.rows, "row")}.` : "This network is not ready yet."),
        problems.length > 0 && h("ul", { class: "net-problems" }, problems.map((p) => h("li", { class: p.level }, h("span", null, p.text), p.fix?.do === "prep" && button(p.fix.words, () => {
          solve(p.fix.prep);
          toast(`Set under Preparation: ${p.fix.words.toLowerCase()}.`);
        })))),
        tail && h("small", null, `${answer.table.target} has a long tail. Learning its logarithm often helps. You find that under "Learn the target on another scale".`),
        !answer.ready && link({ name: which.value }, "Open it in the builder"),
      ].filter(Boolean));
      if (answer.ready && !same(latest, [ref(), answer.ranges, answer.settings])) {
        latest = [ref(), answer.ranges, answer.settings];
        fill(answer, graph);
      }
      changed();
    };
    function fill(answer, graph) {
      const word = (key) => networkSetting(app, graph, key), begun = ref() === params.network ? params : {};
      const beside = (key) => Object.fromEntries(Object.entries(answer.settings).filter(([k]) => k.slice(0, k.lastIndexOf(".")) === key.slice(0, key.lastIndexOf("."))).map(([k, r]) => [r.setting, begun[k] ?? r.value]));
      // For numbers, "What to aim for" above holds the loss.
      const above = (rule) => own.boxes.objective && ["loss", ...Object.keys(app.info.networks.parts.output.settings).filter((k) => app.info.networks.parts.output.settings[k].when?.loss)].includes(rule.setting);
      const drawn = Object.fromEntries(Object.values(answer.settings).filter(above).map((rule) => [rule.setting, rule.value]));
      if (own.boxes.objective) own.boxes.objective.drawn = { objective: drawn.loss === "auto" ? "squared" : drawn.loss, quantile: drawn.level };
      const boxes = Object.entries(answer.settings).filter(([key, rule]) => key in begun || !above(rule)).filter(([key, rule]) => key in begun || !rule.when || counts(rule, beside(key))).map(([key, rule]) => {
        const box = rule.choices ? choiceOf(rule.setting === "loss" ? { ...partsOf(app).output.settings.loss } : rule, begun[key] ?? rule.value, undefined, rule.setting) : input(begun[key] ?? rule.value, { "aria-label": word(key) });
        return { key, rule, box, node: field(word(key), box), standard: String(rule.value) };
      });
      const optimizer = own.boxes.optimizer, sizes = app.info.models.custom_network.usual.learning_rate.optimizer;
      const search = () => { // the check gives the ranges for the first optimizer; another one takes other steps
        const { from, to } = answer.ranges.learning_rate, by = sizes[optimizer.value] / sizes.adamw, right = (v) => Number((v * by).toPrecision(6));
        return searchForm(app, { task, model: "custom_network", boxes: { ...own.fields, ...Object.fromEntries(boxes.map((b) => [b.key, b.node])) }, names: Object.fromEntries(Object.keys({ ...answer.ranges, ...answer.other_ranges }).map((k) => [k, word(k)])), others: Object.fromEntries(Object.entries(answer.other_ranges ?? {}).filter(([k]) => own.boxes[k] || k.includes("."))), changed, space: { ...answer.ranges, learning_rate: { from: right(from), to: right(to) } }, saved: { params: () => plain().params, apply: (params) => fillIn({ ...own.boxes, ...Object.fromEntries(boxes.map((b) => [b.key, b.box])) }, params) } });
      };
      let usual = search();
      optimizer.onchange = () => {
        usual = search();
        toggle();
      };
      const searching = h("div", { hidden: true }), way = select([["own", "Use the values below"], ["search", "Search for good ones"]], old?.tuning && begun === params ? "own" : "own", () => toggle());
      const toggle = () => {
        const on = way.value === "search";
        searching.hidden = !on;
        usual.node.append(stops);
        searching.replaceChildren(...(on ? [usual.node] : []));
        tip.hidden = on;
        if (on) usual.show();
        else for (const one of [...Object.values(own.fields), ...boxes.map((b) => b.node)]) one.hidden = false;
        own.tidy();
        changed();
      };
      const plain = () => {
        const params_ = { network: ref() }, grid = {};
        own.add(params_, grid);
        delete params_[""];
        for (const { key, rule, box, standard } of boxes) {
          if (box.value === standard) continue; // it is as the drawing has it
          if (rule.choices) params_[key] = box.value;
          else {
            const values = box.value.split(",").map((v) => {
              if (v.trim() === "" || Number.isNaN(Number(v))) throw Object.assign(new Error(`${word(key)}: "${v.trim()}" is not a number.`), { control: box });
              return Number(v);
            });
            values.length > 1 ? (grid[key] = values) : (params_[key] = values[0]);
          }
        }
        return { params: params_, grid: Object.keys(grid).length ? grid : null };
      };
      read = () => {
        const asked = plain();
        if (way.value === "own") return { ...asked, ...(compares && compared()) };
        const search = usual.read(), all = { ...asked.grid, ...search.space };
        for (const k of Object.keys(all)) delete asked.params[k];
        return { params: asked.params, grid: null, search: { ...search, space: all }, ...(compares && compared()) };
      };
      for (const one of [...Object.values(own.fields), ...boxes.map((b) => b.node)]) one.hidden = false; // the search hid those it would try
      own.tidy();
      tip.hidden = false;
      const changedOnes = boxes.some((b) => b.box.value !== b.standard);
      const rare = boxes.filter((b) => b.rule.more), others = rare.length > 0 && fold("More settings", rare.map((b) => b.node));
      const inner = fold("Settings of its blocks", h("small", null, "They change the network for this run only. The drawing stays as it is."), boxes.filter((b) => !b.rule.more).map((b) => b.node), others);
      inner.open = changedOnes;
      if (others) others.open = rare.some((b) => b.box.value !== b.standard);
      const training = fold("Settings of the training", h("small", null, "The usual values are filled in. They are a good start."), own.nodes, tip);
      training.open = opened;
      settings.replaceChildren(own.goals, field("Settings", way), searching, training, boxes.length ? inner : "", compares ? compareWith : "");
    }
    spot.replaceChildren(...[
      pytorch && notice("bad", pytorch),
      field("Network", which), versionField, h("div", { class: "row" }, edit, link({}, "All networks")), state, settings,
    ].filter(Boolean));
    ask();
    return undefined;
  })().catch((error) => spot.replaceChildren(problem(error)));
  return { node: spot, read: () => read(), again: () => ask(), open: () => (opened = true), ran(id) {
    from(id);
    [again.checked, before.checked] = [true, false];
  } };
}
