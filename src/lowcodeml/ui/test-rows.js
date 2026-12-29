// The question a table has when a pipeline did not find all of its old test rows again.
import { button, closer, dialog, field, form, h, input, notice, toast } from "./core.js";
import { targetDialog } from "./pages-target.js";

/** What is asked, and the two answers. Both are a person's to give. */
export function testRowsQuestion(app, asked) {
  const { table } = asked;
  return notice("warn", h("div", null, h("b", null, `Which rows of ${table} may models learn from?`), h("p", null, `${asked.says} Until you decide, no model learns from ${table}. Charts, reports and predictions go on.`)),
    h("div", { class: "row" }, button("Set test rows aside again…", () => targetDialog(app, table, "rows")), button("Use these rows anyway…", () => accept(app, asked), "text")));
}

function accept(app, { table, missing, of }) {
  const why = input("", { required: true, maxLength: 500 });
  const { box } = dialog(`Let models learn from ${table}?`, form("Use these rows", async () => {
    await app.act("accept_rows", { table, reason: why.value });
    box.close();
    toast(`Models can learn from ${table} again.`);
    app.reload();
  }, h("p", null, `Up to ${missing} of the ${of} old test rows can be among them. A model that learned from these looks better in its old test than it is.`), field("Why can they be used?", why, "It is kept in the log of the project.")), [closer("Cancel")]);
}
