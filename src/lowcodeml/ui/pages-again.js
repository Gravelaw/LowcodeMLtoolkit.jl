// Do it again: next month's file in the place of the old one, and everything that was made from the table made again.
import { ApiError, button, checkbox, closer, dialog, field, fold, form, h, input, list, notice, num, plural, put, select, table, tell, upload } from "./core.js";
import { icon } from "./icons.js";
import { KINDS, places, usable } from "./pages-add.js";

const settled = (v) => (v === "" ? null : v);

/** Without `outdated`, the dialog begins with the new file. With it, the rows are there and only the rest is behind. */
export async function againDialog(app, name, outdated = false) {
  const project = app.id, hold = h("div", { class: "form" });
  const { box } = dialog(outdated ? `Update everything made from ${name}` : `Do ${name} again with a new file`, hold, []);
  box.classList.add("large");
  /** Another step takes the place of the one before, with its own buttons at the end. */
  const step = (title, body, last = "Cancel") => {
    const row = body.at(-1)?.querySelector?.(".go");
    if (row) {
      row.append(closer(last)(() => box.close(), box));
      row.classList.add("onward");
    }
    box.querySelector("h2").textContent = title;
    box.setAttribute("aria-label", title);
    hold.replaceChildren(...body);
    box.scrollTop = 0;
    box.querySelector("h2").focus({ preventScroll: true });
  };
  if (outdated) {
    const look = await app.run("look_again", { table: name }, `Look at what was made from ${name}`, { always: true }).catch((error) => {
      box.close();
      throw error;
    });
    return look ? choose(look, {}) : box.close();
  }
  return askFile();

  // ---- the file

  function askFile() {
    let file = null;
    const chosen = h("p");
    const say = () => {
      chosen.replaceChildren(file ? h("b", null, file.label) : "No file chosen yet.");
      folder.draw();
    };
    const take = (key, source, label) => {
      file = { key, source, label };
      tell(`${label} chosen.`);
      say();
    };
    const mine = ([one]) => {
      if (!one) return;
      if (usable(one.name)) take(`${one.name}/${one.size}`, { upload: one }, one.name);
      else chosen.replaceChildren(notice("warn", `${one.name} cannot be read. Use a CSV, TSV, Excel, JSON, Parquet, SQLite, DuckDB, SAS, SPSS or Stata file.`));
    };
    const picker = h("input", { type: "file", hidden: true, accept: KINDS.join(","), "aria-label": "Choose the new file", onchange: () => {
      mine(picker.files);
      picker.value = "";
    } });
    const drop = h("div", { class: "drop" }, icon("upload", 36), h("b", null, "Drop the new file here"), button("Choose a file…", () => picker.click()), picker);
    const folder = places(app, drop, {
      one: true,
      find: (root, path) => (file?.key === `${root}:${path}` ? file : null),
      add: (root, [[path, e]]) => take(`${root}:${path}`, { root, file: path }, e.name),
      remove: () => {
        file = null;
        say();
      },
    });
    const sheet = input(""), header = input("", { type: "number", min: 0 }), sql = h("textarea", { rows: 2, class: "mono" });
    const short = select([["", "As the last time"], ["leave_out", "Leave them out"], ["keep", "Read them, with blanks at the end"]]), long = select([["", "As the last time"], ["leave_out", "Leave them out"]]);
    const options = fold("File options", h("small", null, "What is left empty stays as it was when the file before was read."), field("Excel sheet", sheet), field("Row with the column names", header), field("Lines with fewer values than names", short), field("Lines with too many values", long), field("SQL query (SQLite and DuckDB files only)", sql));
    folder.node.addEventListener("dragover", (e) => e.preventDefault());
    folder.node.addEventListener("drop", (e) => {
      e.preventDefault();
      mine(e.dataTransfer.files);
    });
    say();
    step(`Do ${name} again with a new file`, [h("p", null, `Choose next month's file, for example. First you see what differs and what was made from ${name}. Nothing is changed before you say so.`),
      form("Look at the file", async (told) => {
        if (!file) throw new ApiError({ title: "Choose a file first." });
        if (file.source.upload instanceof Blob) {
          const sent = await upload(project, file.source.upload, told);
          if (!sent) return;
          file.source = { upload: sent.upload };
        }
        const read = { sheet: settled(sheet.value.trim()), header_row: header.value === "" ? null : Number(header.value), short_lines: settled(short.value), long_lines: settled(long.value), sql: settled(sql.value.trim()) };
        const said = Object.fromEntries(Object.entries(read).filter(([, v]) => v != null)), source = { ...file.source, ...(Object.keys(said).length ? { options: said } : {}) };
        const look = await app.run("look_again", { table: name, ...source }, `Look at ${file.label}`, { say: told, always: true }).catch((error) => {
          if (["short_lines", "long_lines", "title_rows", "names_or_data"].includes(error.code)) options.open = true;
          error.message = error.message.replace(/ \((?:short|long)_lines = \w+\)/g, "");
          throw error;
        });
        if (look && box.open) choose(look, { ...source, ...look.fits });
      }, folder.node, chosen, options)]);
  }

  // ---- what differs, and what is made again

  function choose(look, source) {
    const { hangs } = look, back = hangs.results.filter((r) => !r.run && !r.stays), stay = hangs.results.filter((r) => r.stays), ofRuns = hangs.results.filter((r) => r.run), dated = [...hangs.results, ...hangs.tables, { table: name, fixed: hangs.fixed }].filter((r) => r.fixed.length);
    const runs = checkbox(false), into = select([["new", "Into a new report. The old one stays as it is"], ["same", "In the place of the old ones"], ["none", "Leave the report alone"]]), title = input("", { maxlength: 120, placeholder: "Made from the title and the file" });
    const named = field("Title of the new report", title);
    // Two questions that only come up when the new rows raise them.
    const repeats = checkbox(false), fresh = select([["", "Choose"], ["fold", "Rows too, like the columns before it"], ["leave", "It stays a column"]]);
    const mayRepeat = field("Repeat these rows", repeats, "Totals of these columns count a repeated row more than once."), becomes = field("What the new column becomes", fresh);
    mayRepeat.hidden = becomes.hidden = true;
    into.addEventListener("change", () => { named.hidden = into.value !== "new"; });
    const part = (words, items) => items.length > 0 && h("li", null, words, items.length > 4 ? fold("Which ones", list(items)) : h("small", null, ` ${items.join(", ")}`));
    const made = h("ul", null, [part(plural(hangs.tables.length, "table"), hangs.tables.map((t) => t.table)), part(plural(hangs.charts.length, "saved chart"), hangs.charts), part(plural(hangs.dashboards.length, "dashboard"), hangs.dashboards),
      part(`${plural(back.length, "result")} of the report`, back.map((r) => r.title)), part(`Test rows of`, hangs.test_rows), part(plural(hangs.runs.length, "model"), hangs.runs.map((r) => `run ${r.run}, ${r.name ?? r.model}`))].filter(Boolean));
    const nothing = !made.childElementCount;
    step(look.file ? `${look.file} for ${name}` : `Update everything made from ${name}`, [
      look.file && h("div", { class: "form" }, h("p", { class: "lead" }, look.same_file ? "This is the same file as before, so no number would change." : `${plural(look.rows, "row")}, before ${num(look.before.rows)} from ${look.before.file}.`),
        look.says.length + look.units.length > 0 ? list([...look.says, ...look.units]) : !look.same_file && h("p", null, "The columns are the same.")),
      look.file && look.missing.length > 0 && notice("warn", `${look.missing.join(", ")} ${look.missing.length === 1 ? "is" : "are"} missing in the new file. If something was made from ${look.missing.length === 1 ? "it" : "them"}, nothing is changed and you are told where it stopped.`),
      nothing ? h("p", null, `Nothing was made from ${name} yet, so only its rows are replaced. Its cleaning steps, types and uses stay.`) : h("div", { class: "form" }, h("h3", null, "What is made again"), made),
      hangs.test_rows.length > 0 && h("p", null, "New test rows are set aside in the same way, so scores before and after come from different rows."),
      dated.length > 0 && notice("warn", h("p", null, `These look at rows by date: ${dated.map((r) => r.table ?? r.title).join(", ")}. A filter on the last month, week, quarter or year moves along. Other dates stay, also all in SQL, and you are told which.`)),
      stay.length > 0 && fold(`${plural(stay.length, "result")} cannot be made again`, list(stay.map((r) => `${r.title}: ${r.stays}`))),
      hangs.live.length > 0 && h("p", null, `${hangs.live.join(", ")} in production ${hangs.live.length === 1 ? "stays" : "stay"} as ${hangs.live.length === 1 ? "it is" : "they are"}.`),
      form(look.file ? "Do it again" : "Update everything", async (say) => {
        const asked = { table: name, ...source, runs: runs.checked, results_too: into.value !== "none", same_report: into.value === "same", title: into.value === "new" ? settled(title.value.trim()) : null, accept_repeats: repeats.checked, new_columns: settled(fresh.value) };
        const done = await app.run("again", asked, look.file ? `Do ${name} again` : `Update everything made from ${name}`, { say, always: true }).catch((error) => {
          const own = { repeats: mayRepeat, new_columns: becomes }[error.code];
          if (own) own.hidden = false;
          error.message = error.message.replace(/ If this is right, say so with accept_repeats\. Otherwise/, " If this is right, tick “Repeat these rows”. Otherwise").replace(/ Say it with new_columns: fold or leave\./, " Choose it below.");
          throw error;
        });
        if (!done) return;
        finished(done);
        if (app.id === project) app.menu().catch(() => {});
      }, hangs.runs.length > 0 && field(`Also train ${plural(hangs.runs.length, "model")} again`, runs, `With the same settings, on the new rows.${ofRuns.length ? ` Without it, ${plural(ofRuns.length, "result")} about runs ${ofRuns.length === 1 ? "stays" : "stay"} as before.` : ""}`),
      hangs.results.length > 0 && field("Results of the report", into), hangs.results.length > 0 && named, mayRepeat, becomes),
    ].filter(Boolean));
  }

  // ---- what came out

  function finished(done) {
    const go = async (page, query) => {
      box.close();
      await app.go(page, query);
    };
    const rows = done.tables.map((t) => ({ table: t.table, before: t.rows_before, now: t.rows }));
    const warn = [...done.tables.flatMap((t) => t.says.map((s) => `${t.table}: ${s}`)), ...done.runs.filter((r) => r.note).map((r) => r.note), ...done.fixed, ...done.beside.map((t) => `${t.table}: ${t.says}`), ...done.kept.map((k) => `${k.table} stayed as it was. ${k.why}`), ...done.left.map((r) => `${r.title} stayed as it was. ${r.why}`), ...done.runs_failed.map((f) => `Run ${f.run} could not be trained again. ${f.why}`)];
    const count = (key, label) => ({ key, label, num: true, render: (r) => num(r[key]) });
    const openReport = async () => {
      if (done.report) await put(`${app.home()}/reports/open`, { name: done.report.id });
      await go("report");
    };
    const ends = h("div", { class: "actions" }, done.results.length > 0 && button("Open the report", openReport, "main"), done.runs.length > 0 && button("Look at the new runs", () => go("model", { run: done.runs[0].run })), !done.same && button("See the overview", () => go("explore", { table: name })), button("Close", () => box.close()));
    step(done.same ? "Nothing to do again" : "Done again", [
      h("p", { class: "lead" }, done.words),
      !done.same && table([{ key: "table", label: "Table" }, count("before", "Rows before"), count("now", "Rows now")], rows, { label: "Tables made again" }),
      warn.length > 0 && notice("warn", "Please look at these:", list(warn)),
      done.results.length > 0 && h("div", { class: "form" }, h("h3", null, "Results, with the numbers from before"), done.results.map((r) => h("div", null, h("b", null, r.title), r.lines.length ? list(r.lines) : h("p", null, "No number changed.")))),
      done.moved.length > 0 && fold(`${plural(done.moved.length, "period")} moved along`, list(done.moved.map((m) => `${m.what}: ${m.was} is now ${m.now}`))),
      ends].filter(Boolean));
    box.addEventListener("close", () => app.id === project && ["data", "explore"].includes(app.page) && app.reload(), { once: true });
  }
}
