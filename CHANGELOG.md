# Changelog

What is new for people who use Ithax-ML, the newest version first. "Do again" says what to repeat after an update, because an older version gave a worse or a wrong answer.

A project made with one version opens in every later one. It may not open in an earlier one, and the app then says so.

## 0.2.0b3 (soon)

- Charts go by their usual names, such as clustermap, scatter plot or violin plot. "Kind of chart" shows them as small pictures, and each explains what it shows, which question it answers and what it needs. The name also stands above the drawn chart.
- New charts: pie and doughnut, with the five largest shares and all others together.
- A search above the questions on Explore finds them by their words, or by the name of a test or chart, such as t-test, chi-squared or Kaplan-Meier.
- The reasons for an answer (SHAP values) are steadier for models where they are estimated: support vector machines, neural networks, stacks and some others. In trials on five tables, single values were off by 40 to 60% less. A chart of them takes about twice as long. Earlier runs and registered models keep the reasons they had; train again to get the new ones.

## 0.2.0b2 (soon)

- A project can be deleted under "Project settings and log", or with `ithax-ml delete`. You see what goes first, and files that you put into its folder yourself stay.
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
- Tables from PostgreSQL, TimescaleDB and ClickHouse can be copied into a project, all rows or only what is new or changed. Passwords stay in the password store of the system.
- A pipeline runs everything again that leads to a finished table: it copies the sources, makes the tables behind it and checks your rules. All tables are replaced at once, or none, and you can go back to an earlier version. It can run on a schedule and write the answers of a model to a file.
- Test rows are also found by the column that names each row, so a corrected value no longer hides them. If some are gone after a run, nothing learns from the table until you say what to do.
- When a newer file brings new columns to a table, an AI assistant hears only their places, such as "column 3", until you have seen the names: in the question before it uses the file, or under "Project settings and log".
- Without a mouse: a list or table is one stop of the Tab key, however many columns it has. The arrow keys move inside it, and letters go to a name. After "Save" and "Set aside", Enter goes on to the next step.
- The pattern of a report can be saved for other projects. Titles and texts that hold a number or a label stay in the project unless you tick them.
- Tables of a report show the unit in the heading.
- Drawn networks: a recommended start for your table, a list view, a range as the answer, more ways of learning, a search over any setting, a look inside (idle units, what Attention looks at), and export as PyTorch or ONNX.
- A run that you train from an advice keeps the reason.
- A count over a time or a size, such as visits in some days, can be predicted for one of it, with every kind of model.
- Forecasts say what a number of periods is in real time, such as "5 periods = 5 seconds", while you type it and in the results. The length of one period that was found from your dates is shown too.
- XGBoost comes with every installation. Before, it needed the extra `gpu`; that name still works. The download grows by about 56 MB on Windows, 3 MB on a Mac and 270 MB on Linux, where it brings a library for graphics cards.
- With Python 3.11, XGBoost could move against a direction that you set for a column when it aimed for the middle, for small errors in percent or for a level. The app now says that this needs Python 3.12 or newer.
- When PyTorch or the part for AI assistants is missing, the app gives the command that fits how it was installed and keeps the parts you have. Forecasts, unusual rows and the preparation say it before you start, too.
- If you close a column to assistants or take rows back while one is at work, its messages follow at once.
- Test rows are also found when a formula, two dates or a query made what you predict, such as visits for each day. Before, another file with the same rows showed them, and a newer version of the file was refused.
- A model file from another project can be added as a version: "Add a model file…" on Deploy, or `ithax-ml model add`. It does not go live by itself, and what only its own project knows is shown as "not known".
- A version can be taken out of use, with a reason, and put back. Services and streams that use the project stop answering with it within seconds.
- A model can start with the computer: Deploy and `ithax-ml model autostart` write the file for Linux or Windows and the commands to install it. The Windows task usually needs no password.
- A stream can read a new file every day, with a pattern such as `--in "events-*.jsonl"`.
- The record of a watched model keeps ids as checksums that need a secret from the project folder, and it can be deleted after a number of days. To bring in a record from another computer, copy the file `use.secret.json` beside it as well.
- A request over HTTP that cannot be read now gets error 422 in the same form as all other errors. Before, it was 400.
- The app asks about columns that together give the target also when the target was cut, such as the days left but never more than 130. It asks on the Data page already, not only after training.
- When the same rows were added again under a new number, such as a new patient number, the split tells how many test rows have a twin among the rows to learn from.
- The note on the word "none" says how many real blanks the column has beside it, because filling the blanks gives them the same word.

**Do again:** if two tables hold the same rows, such as a file and its newer version, and both have test rows of their own, look at their runs once more: they now say if they learned from test rows of the other table. For scores that can be compared, set test rows aside again in the second table and choose "Keep the test rows of" the first one.

If a formula, two dates or a query made what you predict, and another table holds the same rows, set test rows aside again. Until then the other table shows them, also in 0.2.0b1. Then train again what learned from that other table.

If your table has a column with row numbers and you removed its repeated rows with "Fix…", look at the Data page once more: they may still be there. Remove them, set test rows aside again and train again.

If your target was cut at a highest or lowest value, or a row can be there twice under different numbers, look at the notes on the Data page and set test rows aside again. If a new note is there, follow it and train again.

If you use Python 3.11 and trained XGBoost with a direction for a column, and it aimed for the middle, for small errors in percent or for a level, train again with Python 3.12 or newer, or aim for the average.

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
