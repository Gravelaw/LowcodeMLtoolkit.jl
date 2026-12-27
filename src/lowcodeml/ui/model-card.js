// The card of a registered model: what it is for, its scores and its limits. card.py keeps what people say about it.
import { closer, button, dialog, field, form, h, input, notice, save, toast } from "./core.js";

const ASKED = [["meant_for", "Meant for", "Who uses the answers, and for what decision."], ["not_meant_for", "Not meant for", "Uses where it would mislead, such as other countries or a decision about one person."], ["contact", "Whom to ask", "A person or a team."]];

/** The three answers that only people know. `read` gives them, `fill` puts earlier ones into fields that are empty. */
export function cardFields(uses = {}) {
  const fields = ASKED.map(([key, label, hint]) => [key, key === "contact" ? input(uses[key] ?? "") : h("textarea", { rows: 2 }, uses[key] ?? ""), label, hint]);
  return {
    body: fields.map(([, control, label, hint]) => field(label, control, hint)),
    read: () => Object.fromEntries(fields.map(([key, control]) => [key, control.value])),
    fill: (old) => fields.forEach(([key, control]) => { control.value ||= old[key] ?? ""; }),
  };
}

const strong = (text) => text.replaceAll("`", "").split("**").map((part, i) => (i % 2 ? h("b", null, part) : part));
/** The few kinds of lines that a card has: headings, lists, one table and sentences. */
function drawn(text) {
  const out = [];
  for (const line of text.split("\n")) {
    const last = out.at(-1), item = /^ *- (.*)/.exec(line), cells = /^\| (.*?) \| ?(.*?) ?\|$/.exec(line);
    if (/^# /.test(line) || /^\| ?-/.test(line) || line === "| Scores | |" || !line.trim()) continue;
    if (line.startsWith("## ")) out.push(h("h3", null, line.slice(3)));
    else if (item) (last?.tagName === "UL" ? last : out[out.push(h("ul", null)) - 1]).append(h("li", null, strong(item[1])));
    else if (cells) (last?.tagName === "UL" ? last : out[out.push(h("ul", null)) - 1]).append(h("li", null, `${cells[1]}: ${cells[2]}`));
    else out.push(h("p", null, strong(line)));
  }
  return out;
}

/** Read the card of a version, and complete it. */
export async function cardDialog(app, model) {
  const { text, uses, version } = await app.act("model_card", { model }), empty = ASKED.filter(([key]) => !uses[key]).map(([, label]) => label.toLowerCase());
  const answers = cardFields(uses), name = model.split("@")[0];
  const { close } = dialog(`Card of ${name}, version ${version}`, [
    empty.length > 0 && notice("warn", `Not answered yet: ${empty.join(", ")}. This is a failed check when the version is promoted.`),
    h("div", { class: "form" }, drawn(text)),
    form("Save answers", async () => {
      await app.act("model_card", { model, ...answers.read() });
      close();
      toast(`The card of ${name}, version ${version}, has your answers.`);
      app.reload();
    }, h("h3", null, "What only people know"), answers.body),
  ], [() => button("Download", () => save(new Blob([text], { type: "text/markdown" }), `${name}-${version}-card.md`)), closer()]);
}
