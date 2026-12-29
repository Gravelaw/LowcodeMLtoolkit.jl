// "Add data" from a database: connect once, look round, tick columns, choose rows, and copy them into the project.
import { ApiError, button, closer, copyText, describedBy, dialog, field, fitting, form, h, input, more, notice, num, plural, post, problem, progress, select, size, start, table, tell, toast, url, when, wrong } from "./core.js";
import { columnPicker } from "./columns.js";
import { icon } from "./icons.js";

const MOST = 200; // lines in sight; the others are found by their name
const NEEDS = ["password_needed", "password_refused"];
const nameOf = (words) => words.replace(/[^A-Za-z0-9 _-]+/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 64);
/** What the person who runs the source has to tell, by kind. */
const asks = {
  postgresql: "You need five things from the person who runs the database: address, port, name of the database, user and password.",
  clickhouse: "You need five things from the person who runs the database: address, port, name of the database, user and password.",
  influxdb: "You need four things from the person who runs the database: address, port, name of the database and a token.",
  oracle: "You need five things from the person who runs the database: address, port, service name, user and password.",
  delta: "You need the folder where the tables lie, on this computer or on a network drive. Choose the folder of one table, or the one above several.",
};

/**
 * The part "A database" of the dialog. `done(result)` gets the table that was copied, `gone()` says whether the dialog
 * was closed meanwhile. Returns { node, open }: `open` draws the first view.
 */
export function databases(app, { done, gone }) {
  const project = app.id, node = h("div", { class: "remote" });
  const act = (name, params = {}) => post(`projects/${url(project)}/actions/${name}`, params);
  let info = null, turn = 0;

  /** Show a view. Its heading gets the focus, so that the keyboard goes on there and the view is read out. */
  function show(title, path, ...body) {
    const steps = path.map(([words, go]) => h("li", null, button(words, go, "text"))), head = h("h3", { tabindex: -1 }, title);
    const held = node.contains(document.activeElement) || document.activeElement === document.body;
    node.replaceChildren(...[path.length > 0 && h("nav", { "aria-label": "Path" }, h("ol", { class: "crumbs" }, steps, h("li", null, h("b", { "aria-current": "location" }, title)))), head, ...body].filter(Boolean));
    head.classList.toggle("unseen", path.length > 0); // it stands in the path already
    if (held) head.focus({ preventScroll: true });
  }

  /**
   * Ask the server, with words and a way to stop. A password that is missing or was refused is asked in place, and then
   * the same work is done again. Resolves with undefined when another view was opened or it was stopped.
   */
  async function ask(name, words, place, work) {
    const mine = (turn += 1), { node: stage, say } = progress();
    const slow = setTimeout(() => {
      place.replaceChildren(stage);
      say(words, () => act("stop_remote", { connection: name }), null);
    }, 300);
    try {
      const answer = await work();
      if (mine !== turn) return undefined;
      place.replaceChildren();
      return answer;
    } catch (error) {
      if (mine !== turn) return undefined;
      if (NEEDS.includes(error.code)) return new Promise((go) => place.replaceChildren(password(name, error, () => go(ask(name, words, place, work)))));
      place.replaceChildren(error.code === "stopped" ? h("p", null, "Stopped.") : problem(error), h("div", { class: "row" }, button("Try again", () => again(), "text")));
      const again = () => ask(name, words, place, work).then((answer) => answer !== undefined && place.dispatchEvent(new CustomEvent("answer", { detail: answer })));
      return undefined;
    } finally {
      clearTimeout(slow);
    }
  }
  /** Like `ask`, for a view that is drawn from the answer, also when it comes after "Try again". */
  async function draw(name, words, place, work, use) {
    place.addEventListener("answer", (e) => use(e.detail));
    const answer = await ask(name, words, place, work);
    if (answer !== undefined) use(answer);
  }

  function secret(label = "Password") {
    const box = input("", { type: "password", autocomplete: "off", spellcheck: false });
    const eye = button("Show", () => {
      const seen = box.type === "text";
      box.type = seen ? "password" : "text";
      eye.textContent = seen ? "Show" : "Hide";
      eye.setAttribute("aria-pressed", String(!seen));
    }, "text", { "aria-pressed": "false", "aria-label": "Show the password" });
    const words = h("b", null, label), id = `secret-${crypto.randomUUID()}`;
    box.id = id;
    return { box, node: h("div", { class: "field" }, h("label", { for: id }, words), h("div", { class: "with-button" }, box, eye)) };
  }
  function password(name, error, go) {
    const { box, node: asked } = secret(`Password of ${name}`), refused = error.code === "password_refused";
    const made = form("Go on", async () => {
      await act("give_password", { connection: name, password: box.value }).catch((e) => { throw Object.assign(e, { control: box }); });
      go();
    }, h("p", { class: refused ? "bad" : "" }, error.message), asked);
    queueMicrotask(() => box.focus());
    return made;
  }

  const close = () => button("Close", () => app.closeAdd());

  // ---- connections

  async function connections() {
    turn += 1;
    info = await act("connections");
    if (!info.connections.length) return edit();
    const lines = info.connections.map((c) => h("li", null, button([icon("data", 20), h("span", null, c.name), h("small", null, [c.label, c.database].filter(Boolean).join(", ")), icon("next", 16)], () => tables(c), "entry")));
    return show("Your connections", [], h("small", null, "They belong to you and work in all your projects. Ithax-ML only reads from them."), h("ul", { class: "entries" }, lines), h("div", { class: "row" }, button("New connection…", () => edit()), close()));
  }

  /** The form for a connection: a new one, or `old` to change. */
  function edit(old = null) {
    turn += 1;
    const from = old ?? { kind: "postgresql", encryption: "checked", keep: info.store ? "store" : "ask" }, back = info.connections.length > 0;
    const kind = select(Object.entries(info.kinds).map(([key, k]) => [key, k.label]), from.kind, () => fit());
    const address = input(from.address, { required: true, placeholder: "db.example.org", autocapitalize: "off", spellcheck: false }), port = input(from.port, { inputmode: "numeric" });
    const database = input(from.database, { spellcheck: false }), user = input(from.user, { autocomplete: "off", spellcheck: false }), name = input(from.name, { required: true, maxlength: 64, disabled: Boolean(old) });
    const folder = input(from.folder, { spellcheck: false, placeholder: "D:\\lake\\sales" });
    const { box: pass, node: passField } = secret(), kept = h("div", { class: "field" });
    const encryption = select(Object.entries(info.encryption), from.encryption, () => fit());
    const file = h("input", { type: "file", accept: ".pem,.crt,.cer" }), called = input(from.certificate_name, { spellcheck: false }), proxy = input(from.proxy, { placeholder: "http://proxy.example.org:8080", spellcheck: false });
    const proxyField = field("Web proxy", proxy, "Only when you need one to reach the server."), careful = h("div"), summary = h("summary");
    const where = { store: h("input", { type: "radio", name: "keep", value: "store", checked: from.keep === "store" }), ask: h("input", { type: "radio", name: "keep", value: "ask", checked: from.keep !== "store" }) };
    const said = h("div", { role: "status", class: "form" });
    let typing = !old?.password, named = Boolean(old);

    const fit = () => {
      const known = info.kinds[kind.value], others = Object.values(info.kinds).map((k) => String(k.port)), server = known.fields.includes("address");
      if (!port.value || others.includes(port.value)) port.value = known.port ?? "";
      proxyField.hidden = !known.web;
      intro.textContent = asks[kind.value];
      folderField.hidden = server;
      folder.required = !server;
      address.required = server;
      for (const part of [serverRow, databaseRow, encrypted, keep, paster]) part.hidden = !server;
      if (!server) paste.hidden = true;
      userField.hidden = known.secret === "Token";
      databaseField.querySelector("span").textContent = kind.value === "oracle" ? "Service name" : "Database";
      for (const label of [passField.querySelector("label b"), kept.querySelector("b")]) label.textContent = known.secret ?? "";
      keep.querySelector("legend").textContent = `Where to keep the ${known.secret === "Token" ? "token" : "password"}`;
      summary.textContent = `Encryption: ${info.encryption[encryption.value][0].toLowerCase()}${info.encryption[encryption.value].slice(1)}`;
      careful.replaceChildren(...(encryption.value === "unchecked" ? [notice("warn", "Somebody on the way could pretend to be the server, and would get the password. Better ask for the certificate file.")] : []));
      const moved = old && [[address, "address"], [port, "port"], [encryption, "encryption"], [called, "certificate_name"], [proxy, "proxy"]].some(([box, key]) => box.value.trim() !== String(old[key] ?? "")) || file.files.length > 0;
      const open = typing || moved;
      passField.hidden = !open || !known.secret;
      kept.hidden = open || !known.secret;
    };
    const change = () => {
      typing = true;
      fit();
      pass.focus();
    };
    const places = { store: `Kept in ${info.store}`, asked: "Kept until the app closes", file: "Read from a file", variable: "Read from a variable" };
    kept.replaceChildren(h("b", null, "Password"), h("div", { class: "row" }, places[old?.password] ?? "", !["file", "variable"].includes(old?.password) && button("Change", change, "text", { "aria-label": "Change the password" })));
    for (const box of [address, port, called, proxy, file]) box.addEventListener("input", fit);
    for (const box of [database, folder, name]) box.addEventListener("input", () => {
      if (box === name) named = true;
      else if (!named) name.value = nameOf(box === folder ? folder.value.trim().split(/[\\/]/).filter(Boolean).at(-1) ?? "" : database.value);
    });

    /** What stands in the form. The certificate is read here, because the page can't name a file to the app. */
    async function read() {
      const text = file.files[0] ? await file.files[0].text() : null;
      const words = where.store.checked ? "store" : "ask", known = info.kinds[kind.value];
      if (!known.fields.includes("address")) return { connection: { name: name.value.trim(), kind: kind.value, folder: folder.value.trim(), keep: "ask" }, password: null };
      return { connection: { name: name.value.trim(), kind: kind.value, address: address.value.trim(), port: port.value.trim(), database: database.value.trim(), user: known.secret === "Token" ? "" : user.value.trim(), encryption: encryption.value, certificate: old?.certificate, certificate_text: text, certificate_name: called.value.trim(), proxy: known.web ? proxy.value.trim() : "", keep: words }, password: passField.hidden ? null : pass.value };
    }
    const at = { folder, address, port, database, user, name, password: pass, certificate: file, certificate_name: called, proxy, encryption };
    /** The field that a refusal is about. */
    const blamed = (error) => {
      const key = error.code === "password_refused" || error.code === "password_needed" ? "password" : error.details?.[0]?.field ?? { unknown_host: "address", refused: "port", no_database: "database", no_encryption: "port", certificate: "certificate", certificate_name: "certificate_name", certificate_file: "certificate", proxy: "proxy", no_folder: "folder" }[error.details?.[0]?.reason];
      if (key === "password") change();
      if (at[key]?.closest("details")) at[key].closest("details").open = true;
      return Object.assign(error, { details: [], control: at[key] });
    };
    /** What is wrong stands at its field, else above the buttons. What was typed stays, but for the password. */
    const fault = (error) => {
      const { control } = blamed(error);
      if (!control) return said.replaceChildren(problem(error));
      const words = h("small", { class: "bad", role: "alert" }, error.message);
      made.querySelectorAll("small.bad[role]").forEach((n) => n.remove());
      control.closest(".field").append(words);
      if (control === pass) pass.value = "";
      wrong(control, words);
      control.addEventListener("input", () => words.remove(), { once: true });
      return undefined;
    };
    const result = (found) => [h("p", null, h("b", null, "Connected."), found.says.replace(/^Connected\./, "")), ...found.warns.map((w) => notice("warn", w))];
    async function test(asked) {
      const { node: stage, say } = progress(), called_ = asked.connection.name || "new";
      said.replaceChildren(stage);
      say("Connecting", () => act("stop_remote", { connection: called_ }), null);
      // With no new password the kept one is used, which belongs to the name.
      const mine = { ...asked, connection: { ...asked.connection, name: called_ } };
      try {
        return await act("test_connection", mine);
      } finally {
        said.replaceChildren();
      }
    }
    async function save(asked) {
      await act("save_connection", { ...asked, before: old?.name ?? null });
      info = await act("connections");
      return tables(info.connections.find((c) => c.name === asked.connection.name));
    }
    const keepIt = (asked, words) => button(words, () => save(asked).catch(fault));
    const tests = button("Test", async () => {
      try {
        said.replaceChildren(...result(await test(await read())));
      } catch (error) {
        fault(error);
      }
    });
    const intro = h("p"), folderField = field("Folder", folder, "Several tables may lie up to three folders below it."), databaseField = field("Database", database), userField = field("User", user);
    const serverRow = h("div", { class: "two address" }, field("Address", address), field("Port", port)), databaseRow = h("div", { class: "two" }, databaseField, userField);
    const paster = button("Paste a connection address", () => {
      paste.hidden = !paste.hidden;
      if (!paste.hidden) paste.querySelector("input").focus();
    });
    const made = form("Save connection", async () => {
      const asked = await read();
      if (!asked.connection.name) return fault(new ApiError({ title: "Give the connection a name, such as shop.", details: [{ field: "name" }] }));
      let found;
      try {
        found = await test(asked);
      } catch (error) {
        fault(error);
        if (error.code === "source") said.append(h("div", { class: "row" }, keepIt(asked, "Save it all the same"))); // the server may only be away today
        return undefined;
      }
      if (found.admin) return said.replaceChildren(...result(found), h("div", { class: "row" }, keepIt(asked, "Use this account all the same")));
      return save(asked).catch(fault);
    },
    intro, h("div", { class: "row" }, button("Copy a message that asks for this", () => copyText(info.messages[kind.value])), paster));
    const pasted = input("", { type: "password", autocomplete: "off", placeholder: "postgresql://…", oninput: async () => {
      const text = pasted.value.trim();
      if (!/^\w+:\/\/\S+/.test(text)) return;
      try {
        const found = await act("read_address", { address: text });
        kind.value = found.kind;
        for (const [key, box] of [["address", address], ["port", port], ["database", database], ["user", user], ["password", pass]]) if (found[key] != null) box.value = found[key];
        if (!named) name.value = nameOf(database.value);
        if (found.password) typing = true;
        fit();
        pasted.value = "";
        paste.hidden = true;
        tell("The address was read into the fields.");
        (pass.value ? name : pass).focus();
      } catch (error) {
        wrong(pasted, pasteHint);
        pasteHint.textContent = error.message;
      }
    } }), pasteHint = h("small", null, "It fills the fields below and is not kept. It is hidden, because it can hold the password."), paste = h("div", { hidden: true }, h("label", { class: "field" }, h("span", null, "Connection address"), pasted, pasteHint));
    const row = made.querySelector(".go"), encrypted = h("details", null, summary, h("div", { class: "folded" }, field("Encryption", encryption), careful,
      field("Certificate file", file, old?.certificate ? "One is kept. Choose another to replace it." : "Only when the server has a certificate of its owner's own."), field("Name on the certificate", called, "Only when you reach the server by another address, as through a tunnel."), proxyField));
    const keep = h("fieldset", null, h("legend", null, "Where to keep the password"),
      info.store && h("label", { class: "check" }, where.store, h("span", null, `Keep it in ${info.store}`)), h("label", { class: "check" }, where.ask, h("span", null, "Always ask")),
      h("small", null, info.store ? "Ithax-ML never writes it into a project. Another program that runs as you could read it there." : "This computer has no password store that the app can use. If it should never ask, put the password into a file and name the file in a variable: see “Databases” in the guide."));
    row.before(paste, h("div", { class: "two" }, field("Kind", kind, "Ask if you don't know."), field("Name here", name, old ? "Projects know it by this name." : "What you want to call it, such as shop.")),
      folderField, serverRow, databaseRow, kept, passField, keep, encrypted, said);
    row.append(tests, button("Cancel", () => (old ? tables(old) : back ? connections() : app.closeAdd())));
    fit();
    show(old ? `Change ${old.name}` : "New connection", back ? [["Connections", connections]] : [], made);
  }

  function remove(c) {
    show(`Remove ${c.name}`, [["Connections", connections], [c.name, () => tables(c)]], h("p", null, `This forgets the connection and its password on this computer. The tables that you copied stay, but can't be brought up to date any more.`),
      h("div", { class: "row" }, button("Remove connection", () => act("remove_connection", { connection: c.name }).then(() => {
        toast(`Removed ${c.name} and its password.`);
        return connections();
      }), "delete"), button("Keep it", () => tables(c))));
  }

  // ---- tables

  async function tables(c) {
    const place = h("div", { class: "form", role: "status" }), list = h("div", { class: "form" });
    show(c.name, [["Connections", connections]], place, list, h("div", { class: "row" }, more(button("Change connection…", () => edit(c)), button("Remove connection…", () => remove(c))), close()));
    await draw(c.name, `Asking ${c.name} for its tables`, place, () => act("remote_tables", { connection: c.name }), ({ tables: all }) => {
      const search = input("", { type: "search", placeholder: "Search tables", "aria-label": "Search tables", oninput: () => lines() }), entries = h("ul", { class: "entries" }), count = h("small", { role: "status" });
      const several = new Set(all.map((t) => t.schema)).size > 1;
      const lines = () => {
        const wanted = search.value.trim().toLowerCase(), found = all.filter((t) => `${t.schema}.${t.name} ${t.about}`.toLowerCase().includes(wanted)), shown = found.slice(0, MOST);
        let last = null;
        entries.replaceChildren(...shown.flatMap((t) => {
          const head = several && t.schema !== last ? [h("li", { class: "group" }, h("small", null, t.schema))] : [];
          last = t.schema;
          const facts = [t.kind !== "table" && t.kind, t.rows != null && `about ${plural(t.rows, "row")}`, t.bytes > 0 && size(t.bytes)].filter(Boolean).join(", ");
          return [...head, h("li", null, button([icon("table", 20), h("span", null, t.name, t.about && h("small", null, t.about)), h("small", null, facts || "size not known")], () => columns(c, t), "entry"))];
        }), ...(found.length ? [] : [h("li", { class: "nothing" }, all.length ? "No table has this name or explanation." : `${c.name} shows no tables to this account. Ask for the right to read them.`)]));
        count.textContent = found.length > shown.length ? `The first ${num(MOST)} of ${num(found.length)} tables. Search for the others.` : wanted ? plural(found.length, "table") : "";
      };
      lines();
      list.replaceChildren(all.length >= 12 ? search : "", entries, count);
    });
  }
  // Up and down move from line to line, as in the list of files.
  node.addEventListener("keydown", (e) => {
    const list = e.target.closest?.(".entries"), rows = list ? [...list.querySelectorAll("button.entry")] : [], now = rows.indexOf(document.activeElement);
    const next = { ArrowDown: now + 1, ArrowUp: now - 1, Home: 0, End: rows.length - 1 }[e.key];
    if (next == null || now < 0) return;
    e.preventDefault();
    rows[Math.max(0, Math.min(rows.length - 1, next))].focus();
  });

  // ---- one table: columns, rows, copy

  async function columns(c, t) {
    const full = `${t.schema}.${t.name}`, place = h("div", { class: "form", role: "status" }), rest = h("div");
    show(full, [["Connections", connections], [c.name, () => tables(c)]], place, rest);
    await draw(c.name, `Asking ${c.name} for the columns`, place, () => act("remote_columns", { connection: c.name, table: { schema: t.schema, name: t.name } }), (found) => rest.replaceChildren(chooser(c, t, found)));
  }

  function chooser(c, t, found) {
    const usable = found.columns.filter((k) => k.usable), closed = found.columns.filter((k) => !k.usable), personal = usable.filter((k) => k.personal), names = Object.keys(app.view.tables);
    const picker = columnPicker("Columns", usable.map((k) => k.name), usable.filter((k) => !k.personal).map((k) => k.name), { notes: Object.fromEntries(usable.map((k) => [k.name, [k.type, k.about, k.note].filter(Boolean).join(", ")])) });
    const past = found.history ?? [], version = select([["", "The newest, also at each update"], ...past.map((v) => [String(v.version), [`Version ${v.version}`, v.time && when(v.time), v.what].filter(Boolean).join(", ")])], "");
    const rows = whichRows(c, usable, info), count = h("p", { role: "status" }), preview = h("div", { class: "form" }), question = h("div");
    const wanted = nameOf(t.name) || "table", name = input(wanted, { required: true, maxlength: 64, oninput: () => replaces() }), like = select([["", "Work it out from the values"], ...names.map((n) => [n, `Same as "${n}"`])], "");
    const nameHint = h("small");
    let fits = null, large = false, timer = 0, asked = 0;
    const replaces = () => {
      const old = app.view.tables[name.value.trim()];
      nameHint.textContent = old ? `Replaces the ${plural(old.original.rows, "row")} of ${name.value.trim()}. Its fixes, types and uses stay.` : "";
      nameHint.className = old ? "warn" : "";
    };
    replaces();
    describedBy(name, nameHint);
    const recipe = () => ({ connection: c.name, table: { schema: t.schema, name: t.name, ...(version.value === "" ? {} : { version: Number(version.value) }) }, columns: picker.chosen, ...rows.read() });
    /** How many rows it would be, a moment after the last change. Not told while something is still to be filled in. */
    const estimate = () => {
      clearTimeout(timer);
      large = false;
      const mine = (asked += 1);
      timer = setTimeout(async () => {
        if (!node.contains(count)) return;
        try {
          const about = await act("remote_estimate", recipe());
          if (mine === asked) count.textContent = about.says;
        } catch (error) {
          if (mine === asked) count.textContent = ["usage", "field", "period"].includes(error.code) ? "" : error.message;
        }
      }, 500);
    };
    const changed = () => {
      question.replaceChildren();
      preview.replaceChildren();
      fits = null;
      estimate();
    };
    const look = button("Show 200 rows", async () => {
      const place = h("div");
      preview.replaceChildren(place);
      await draw(c.name, `Asking ${c.name} for some rows`, place, async () => act("remote_preview", recipe()), (seen) => {
        const box = table(seen.columns.map((key) => ({ key, num: typeof seen.rows.find((r) => r[key] != null)?.[key] === "number" })), seen.rows, { label: `Rows of ${t.name}` });
        preview.replaceChildren(h("small", null, seen.rows.length ? `The first ${plural(seen.rows.length, "row")} that ${c.name} sent. They are not kept.` : "No rows fit."), seen.rows.length ? box : "", ...seen.notes.map((n) => h("small", null, n)));
      });
    });
    const copy = async (say) => {
      if (!picker.chosen.length) throw new ApiError({ title: "Tick at least one column." });
      const params = { ...recipe(), name: name.value.trim(), like: like.value || null, large, ...fits?.read() };
      question.replaceChildren();
      try {
        const { result } = await start(project, "copy_table", params, `Copy ${t.name} from ${c.name}`, say);
        if (result) done(result);
      } catch (error) {
        if (gone()) return void toast(error.message, true);
        if (NEEDS.includes(error.code)) question.replaceChildren(password(c.name, error, () => made.requestSubmit()));
        else if (error.code === "large") {
          question.replaceChildren(notice("warn", error.message, h("div", { class: "row" }, button("Copy all the same", () => {
            large = true;
            made.requestSubmit();
          }))));
          question.querySelector("button").focus();
        } else if (error.code === "misfits") {
          fits = fitting(error);
          question.replaceChildren(notice("warn", `These rows do not fit ${like.value || name.value.trim()}. Nothing was copied yet. Choose what happens to these values, then copy again.`), fits.node);
        } else throw Object.assign(error, { details: [] });
      }
    };
    const leftOut = personal.length > 0 && h("small", null, `Not ticked, because ${personal.length === 1 ? "its name looks" : "their names look"} personal: ${personal.slice(0, 6).map((k) => k.name).join(", ")}${personal.length > 6 ? " and more" : ""}. Anyone at this computer can read a copy, and a person who is deleted in ${c.name} stays in it.`);
    const made = form("Copy into project", copy, picker, leftOut, closed.length > 0 && h("small", null, `Can't be copied: ${closed.map((k) => `${k.name} (${k.note || k.type})`).join(", ")}.`), found.versions && h("small", null, `${c.name} keeps old versions of a row for a while. Only the newest one is copied.`),
      past.length > 0 && field("Version", version, "Older versions can be missing after a clean-up."), rows.node, count, h("div", { class: "row" }, look, h("small", null, "Can take long on a view.")), preview,
      h("div", { class: "two" }, h("label", { class: "field" }, h("span", null, "Table name"), name, nameHint), names.length > 0 && field("Types and uses", like)), question);
    made.querySelector(".go").append(close());
    picker.addEventListener("change", changed);
    version.addEventListener("change", changed);
    rows.node.addEventListener("input", changed);
    rows.node.addEventListener("change", changed);
    estimate();
    return made;
  }

  return { node, open: () => (node.childElementCount ? null : connections().catch((error) => node.replaceChildren(problem(error)))) };
}

/**
 * What the app has to ask before it reads a database: a password, the yes of this computer, or whether many rows are
 * wanted. Resolves with the settings to go on with, null when the question was left open, and undefined when the error is
 * no such question.
 */
export async function answerTo(app, error, many = "Copy all the same") {
  const act = (action, given) => post(`projects/${url(app.id)}/actions/${action}`, given);
  const asks = (heading, label, answer, ...body) => new Promise((go) => {
    let given = null;
    const { box } = dialog(heading, form(label, async () => {
      given = await answer();
      box.close();
    }, body), [closer("Cancel")]);
    box.addEventListener("close", () => go(given));
  });
  const from = error.details?.[0]?.connection;
  if (NEEDS.includes(error.code)) {
    const box = input("", { type: "password", autocomplete: "off" });
    return asks(`Password of ${from}`, "Go on", () => act("give_password", { connection: from, password: box.value }).then(() => ({})), h("p", null, error.message), field("Password", box));
  }
  if (error.code === "connection_consent") return asks("Read from a database?", "Yes, read it", () => act("allow_connection", { wanted: error.details }).then(() => ({})), h("p", null, error.message), h("small", null, "This project was not used with that connection on this computer yet. If somebody else gave it to you, look first at what it does."));
  if (error.code === "large") return asks("Many rows", many, () => ({ large: true }), h("p", null, error.message));
  return undefined;
}

/**
 * Run a job that reads databases. What the app has to ask comes in a dialog, and after the answer the job goes on. Gives
 * the result, and undefined when it was cancelled or a question was left open. Any other error is thrown.
 */
export async function askingFor(app, kind, params, title, { many, ...options } = {}) {
  for (let given = params; ;) {
    try {
      return await app.run(kind, given, title, options);
    } catch (error) {
      const more = await answerTo(app, error, many);
      if (more === undefined) throw error;
      if (!more) return undefined;
      given = { ...given, ...more };
    }
  }
}

/** The same for a page that has no place of its own for an error. Then it is said, and the result is null. */
export async function asking(app, kind, params, title) {
  try {
    return await askingFor(app, kind, params, title, { always: true });
  } catch (error) {
    if (kind !== "refresh_pipeline" || ["locked", "stale"].includes(error.code)) toast(error.message, true); // else the page of the pipeline says it
    return null;
  }
}

/** Copy a table once more, with the rows that the database has now. */
export async function updateCopy(app, name) {
  const { source, options } = app.view.tables[name];
  const [kind, params] = source.live ? ["save_query", { sql: options.sql, name, fresh: true }] : ["update_copy", { table: name }];
  const result = await asking(app, kind, params, `Update ${name}`);
  if (!result) return undefined;
  toast([`Updated ${name}. ${plural(result.rows, "row")} now.`, result.now_outdated?.length > 0 && `Now out of date: ${result.now_outdated.join(", ")}.`].filter(Boolean).join(" "));
  return app.reload();
}

/** "Which rows?": all, a period, and conditions that all have to hold. `read` gives {since, where}. */
function whichRows(c, columns, info) {
  const days = columns.filter((k) => ["date", "datetime", "moment"].includes(k.target)).map((k) => k.name), lines = [], must = Boolean(info.kinds[c.kind]?.period);
  const kind = select([...(must ? [] : [["all", "All rows"]]), ...(days.length ? [["last", "Only the last months, weeks or days"], ["between", "Only between two dates"]] : [])], must ? "last" : "all", () => fit());
  const day = select(days, days[0], null, {}), count = input(must ? "30" : "24", { type: "number", min: 1 }), unit = select(info.units, must ? "days" : "months", null, { "aria-label": "Unit" }), first = input("", { type: "date" }), last = input("", { type: "date" });
  const by = field("By the date in", day), long = h("div", { class: "two" }, field("How many", count), field("Unit", unit)), dates = h("div", { class: "two" }, field("From", first), field("To", last, "This day counts, too.")), box = h("div", { class: "form" });
  const fit = () => {
    by.hidden = kind.value === "all";
    long.hidden = kind.value !== "last";
    dates.hidden = kind.value !== "between";
  };
  const draw = () => box.replaceChildren(...lines.map((l) => l.node));
  const add = () => {
    const column = select(columns.map((k) => k.name), columns[0]?.name, () => suit(), { "aria-label": "Column" }), op = select([["=", ""]], "=", () => suit(), { "aria-label": "Test" }), value = input("", { "aria-label": "Value" });
    const yes = select([["true", "yes"], ["false", "no"]], "true", null, { "aria-label": "Value" });
    const suit = () => {
      const { target } = columns.find((k) => k.name === column.value), before = op.value;
      const able = Object.entries(info.ops).filter(([key]) => target !== "boolean" || ["=", "!=", "blank", "not_blank"].includes(key));
      op.replaceChildren(...able.map(([key, words]) => h("option", { value: key, selected: key === before }, words)));
      const none = ["blank", "not_blank"].includes(op.value);
      value.type = ["date", "datetime", "moment"].includes(target) && op.value !== "in" ? "date" : "text";
      value.placeholder = op.value === "in" ? "open, paid" : "";
      value.hidden = none || target === "boolean";
      yes.hidden = none || target !== "boolean";
    };
    const line = { node: h("div", { class: "condition" }, column, op, value, yes, button("Remove", () => {
      lines.splice(lines.indexOf(line), 1);
      draw();
      box.dispatchEvent(new Event("change", { bubbles: true }));
      more_.focus();
    }, "text", { "aria-label": "Remove this condition" })), read: () => ({ column: column.value, op: op.value, ...(op.value.endsWith("blank") ? {} : { value: yes.hidden ? value.value : yes.value }) }) };
    suit();
    lines.push(line);
    draw();
    column.focus();
  };
  const more_ = button("Add a condition", add, "text");
  fit();
  return {
    node: h("fieldset", { class: "form" }, h("legend", null, "Which rows?"), kind, by, long, dates, box, h("div", { class: "row" }, more_, h("small", null, `${c.name} chooses the rows, so only these travel. All conditions have to hold.${must ? " It does not say how much there is, so a period is needed." : ""}`))),
    read: () => ({ where: lines.length ? lines.map((l) => l.read()) : null, since: kind.value === "all" ? null : { column: day.value, ...(kind.value === "last" ? { last: Number(count.value), unit: unit.value } : { from: first.value || null, to: last.value || null }) } }),
  };
}
