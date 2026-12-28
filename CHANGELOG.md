# Changelog

What is new for people who use Ithax-ML, the newest version first. "Do again" says what to repeat after an update, because an older version gave a worse or a wrong answer.

A project made with one version opens in every later one. It may not open in an earlier one, and the app then says so.

## 0.2.0b2

- "Replace values…" also finds letters inside a text or a pattern, ignores capitals if you like, and works on numbers, dates and yes/no. Such a column stays what it is; when a new value does not fit, the app asks.
- Before you save a fix, the page names different values that become the same.
- "Repair broken letters…" turns `SÃ£o` back into `São`, and "Found" names the columns that need it. "Tidy up text…" can take accents off.
- "Split a column…", "Put columns together…" and "Take a part out of a text…" work without a formula. New functions in formulas: `part`, `part_by`, `rest`, `cut`, `inside`, `number_in`, `join` and `join_all`.
- "Choose these rows" beside a picture on "Clean this table": keep or remove the rows you clicked on, or save a fix for them only.
- "Remove repeated rows…" asks which one stays: the first, the last, the one with the highest or lowest value, or none.
- "Find nearly the same records…" shows pairs of rows that may be the same person or thing, side by side. You say which are the same; a split then keeps them together, and "Remove repeated rows…" can merge them, with a rule for each column.
- "Correct one value…" changes one cell, with the reason in the log. The row is found by its ID, so sorting or a new file never moves the correction to another row.
- Parquet files with lists or fields inside fields can be imported. "Combine tables" gives each entry of a list a row, and "Split a column…" gives it a column.
- "Swap rows and columns" on "Combine tables" turns a table on its side.
- "Order or leave out columns…" changes the order for tables, files and SQL, and hides columns without deleting them.

## 0.2.0b1

The first beta.

- From a data file to a cleaned table, a chart, a test, a model or a forecast, in the browser, on the command line or in Python.
- Test rows are set aside before a model learns, and stay closed until you open them.
- Models can be compared, explained, registered, served and exported as a project that runs without the app.
- AI assistants that speak MCP can do the same work, within the limits you set.

**Came from GitHub before?** Run `uv tool uninstall lowcodeml` once, then install `ithax-ml` as the [README](https://github.com/Gravelaw/LowcodeMLtoolkit.jl#install) says. If you had extras, name them again, such as `ithax-ml[mcp]`. If an AI assistant is connected, run `ithax-ml mcp my-projects --setup` and paste the new text. Projects, saved models and scripts with `import lowcodeml` work as they are; `import ithax_ml` is the same thing under the new name. A folder that was packed to repeat a report may ask for Ithax-ML 0.1.0, which was only on GitHub: install this version instead.

**Do again:** add Excel files again that hold numbers with more than 9 decimals, if you added them before 27 December 2026. Earlier versions cut those numbers. Then make again what you built on them; the app marks it as out of date.
