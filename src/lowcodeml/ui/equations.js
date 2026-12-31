// Combine tables: new columns of the result from an equation, one value for each of its rows.
import { ApiError, button, closer, dialog, field, form, h, input, notice } from "./core.js";
import { formulaBox } from "./formula.js";
import { formulaName } from "./pages-clean.js";

const refuse = (title) => {
  throw new ApiError({ title });
};

/**
 * The dialog for one equation. columns, kinds: those of the result before it, all: the equations there are, at: the
 * place of the one to change, text: what to begin with, check(equations): a promise of what each of them gives.
 */
export function equationDialog(app, { columns, kinds, all, at = all.length, text = "", check, done }) {
  const old = all[at], name = input(old?.name ?? "", { maxlength: 100, required: true }), before = all.slice(0, at);
  const rest = columns.filter((c) => !all.slice(at).some((e) => e.name === c));
  const plain = Object.fromEntries(rest.map((c) => [c, kinds[c] === "time" ? "date" : kinds[c]]));
  const box = formulaBox({ app, columns: rest, kinds: plain }, old?.formula ?? text, { label: "Equation", written: formulaName, refuse,
    hint: "It is worked out for each row of the result. It can use every column there, also a summary and the new columns above it.",
    check: async (formula) => (await check([...before, { name: "the new column", formula }])).at(-1) });
  const { close } = dialog(old ? `Change ${old.name}` : "New column from an equation", form(old ? "Change" : "Add", async () => {
    const called = name.value.trim(), formula = box.read();
    if (rest.some((c) => c.toLowerCase() === called.toLowerCase())) refuse(`There is a column called ${called} already. Choose another name.`);
    const made = [...before, { name: called, formula }, ...all.slice(at + 1)], found = await check(made);
    if (found[at].wrong) refuse(found[at].wrong);
    close();
    done(made);
  }, field("Name of the new column", name), box.node), [closer("Cancel")]);
}

/** The equations of the result as chips, and what is wrong with one that does not work any more. */
export function equationList(equations, { change, remove }) {
  return equations.length > 0 && h("div", { class: "form" }, h("div", { class: "chosen-ways", role: "group", "aria-label": "New columns from equations" }, equations.map((e, i) => h("span", { class: "chip" }, button(`${e.name} = ${e.formula}`, () => change(i), "text", { "aria-label": `Change ${e.name}` }), button("×", () => remove(i), "text", { "aria-label": `Remove ${e.name}` })))),
    equations.map((e, i) => (e.wrong ? notice("bad", `${e.name}: ${e.wrong}`, button("Change it", () => change(i), "text"), button("Leave it out", () => remove(i), "text")) : e.blank > 0 && h("small", null, `${e.name} is blank in ${e.blank} of these ${e.looked_at} rows, because a part of it is blank there or it would divide by zero.`))));
}
