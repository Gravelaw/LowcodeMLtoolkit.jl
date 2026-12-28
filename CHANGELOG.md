# Changelog

What is new for people who use Ithax-ML, the newest version first. "Do again" says what to repeat after an update, because an older version gave a worse or a wrong answer.

A project made with one version opens in every later one. It may not open in an earlier one, and the app then says so.

## 0.2.0b2 (soon)

- The guide is now a site with one short page for each task, with search and a list of all commands and Python methods.
- A copy or a newer version of a file can keep the test rows of the first one, so that the scores of both can be compared. "Set test rows aside" proposes it. A test row stays one when its answer is another one now.
- A run says when it learned from test rows of another table, and when its test rows were open before it was scored.
- Test rows are found in more places: in columns that a combined table copied, in copies and queries of such a table, and in a copy whose columns have new names. Where nobody can tell, a note says so.
- An assistant could hear the name of a very small group when a newer file brought it and "Do it again" took longer. It no longer does.
- When you undo or change "remove repeated rows" after test rows were set aside, the rows that repeat a test row stay out of sight with it. So do the other rows of a test person, when the step kept one row for each person.
- Repeated rows are judged by one rule everywhere: when they are cleaned, counted, set aside and scored. They are called copies only when there are far more of them than chance makes. In between, you get the number and decide yourself.
- "Fix…" for repeated rows works beside a column with row numbers. Before, it removed nothing there.
- Columns may have names such as "count", "rows" or "sum" in many more places. Before, about twenty parts of the app failed with them, and a target of words named "count" could not be used to set test rows aside.
- Months whose numbers start again at 1 no longer hide rows of each other, and a table with few different values can be updated while its old rows are all there.
- Without a mouse: a list or table is one stop of the Tab key, however many columns it has. The arrow keys move inside it, and letters go to a name. After "Save" and "Set aside", Enter goes on to the next step.
- The pattern of a report can be saved for other projects. Titles and texts that hold a number or a label stay in the project unless you tick them.
- Tables of a report show the unit in the heading.
- Forecasts say what a number of periods is in real time, such as "5 periods = 5 seconds", while you type it and in the results. The length of one period that was found from your dates is shown too.
- When a newer file brings new columns to a table, an AI assistant hears only their places, such as "column 3", until you have seen the names: in the question before it uses the file, or under "Project settings and log".
- XGBoost comes with every installation. Before, it needed the extra `gpu`; that name still works. The download grows by about 56 MB on Windows, 3 MB on a Mac and 270 MB on Linux, where it brings a library for graphics cards.
- When PyTorch or the part for AI assistants is missing, the app gives the command that fits how it was installed and keeps the parts you have. Forecasts, unusual rows and the preparation say it before you start, too.
- If you close a column to assistants or take rows back while one is at work, its messages follow at once.

**Do again:** if two tables hold the same rows, such as a file and its newer version, and both have test rows of their own, look at their runs once more: they now say if they learned from test rows of the other table. For scores that can be compared, set test rows aside again in the second table and choose "Keep the test rows of" the first one.

If your table has a column with row numbers and you removed its repeated rows with "Fix…", look at the Data page once more: they may still be there. Remove them, set test rows aside again and train again.

## 0.2.0b1

The first beta on PyPI: `uv tool install ithax-ml`.

- From a data file to a cleaned table, a chart, a test, a model or a forecast, in the browser, on the command line or in Python.
- Test rows are set aside before a model learns, and stay closed until you open them.
- Models can be compared, explained, registered, served and exported as a project that runs without the app.
- AI assistants that speak MCP can do the same work, within the limits you set.

**Came from GitHub before?** Run `uv tool uninstall lowcodeml` once, then install `ithax-ml`. If you had extras, name them again, such as `"ithax-ml[mcp]"`. If an AI assistant is connected, run `ithax-ml mcp my-projects --setup` and paste the new text. Projects, saved models and scripts with `import lowcodeml` work as they are; `import ithax_ml` is the same thing under the new name. A folder that was packed to repeat a report may ask for Ithax-ML 0.1.0, which was only on GitHub: install this version instead.

**Do again,** if you used it from GitHub before 28 December 2026:

- Set test rows aside again and train again if rows are kept together by a group, if a table may hold copies of rows or was made by stacking, or if a column says how a series ended. The score on the test rows could be off.
- Train random forests again on tables with up to a few thousand rows. They hardly used columns with four or more labels.
- Predict again where a table of the project had fixes of its own. They were left out.
- Run a logistic regression again if one of its groups had no case, or only cases.
- Add Excel files again that hold numbers with more than 9 decimals. They were cut. Then make again what you built on them.
- In scores of your own, use `smallest` or `largest` instead of `min` or `max` of a single value.
