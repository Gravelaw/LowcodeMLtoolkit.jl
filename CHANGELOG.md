# Changelog

What is new for people who use Ithax-ML, the newest version first. "Do again" says what to repeat after an update, because an older version gave a worse or a wrong answer.

A project made with one version opens in every later one. It may not open in an earlier one, and the app then says so.

## 0.2.0b5 (soon)

**New**

- **Combine tables, all in one picture:** each added table has a note beside it that says what needs a look, how many rows match and what you can do about it. **Details** opens the rest. The notes and buttons that stood in several places below are gone.
- **Summaries in one line per column:** Combine tables suggests what fits each column, and a menu has the others. New are percentiles, the middle half, range, share above or below a limit, ever and never, days between, and how many values there are. First, last, change and trend now also work without matching by time.
- **Your own summary in SQL,** checked while you type and tried on a few groups before you use it. You can save it for all projects.
- **A new column from an equation** on the combined table, such as `last_weight / height ** 2`. Updates, pipelines and predictions work it out again.
- **Assistants can propose both.** A person sees the text and says yes before anything is saved.
- **Summarize one table:** one row for each value, range of a number or step of time, or several of them together, such as each machine and 15 minutes. With the same summaries. Under Combine tables, or `ithax-ml group-by`, `p.group_by`, and for assistants: see [Summarize one table](https://gravelaw.github.io/ithax-ml/data/summarize/).
- **Folding is easy to see and to use:** a larger arrow stands before each heading, a click anywhere on that line folds the part, and a folded part keeps one line that says what is in it.
- **Long pages have a bar that stays at the top,** with a link to each part and **Fold all**. On a large monitor, Combine tables shows your choices and the result beside each other.
- **The picture of Combine tables keeps its height** when you add tables, and scrolls to the new one.
- **Models that leave out weak columns:** ridge and logistic regression, and ridge forecasts, have the setting "Drop columns". The run names the columns that were dropped.
- **A model you can read:** LightGBM and XGBoost can learn one curve per column (`curves=yes`). The page draws the whole model, and says which pairs of columns act together. `ithax-ml curves 1` prints it. Assistants read it with the tool `model_curves`.
- **Order within lists:** which horse of a race, which product of a search comes first? Name the column with the lists under "Put rows in order within lists" (`--within race`). The run gets scores for the order and a picture of how often a right row is near the top, and predictions tell the place of each row. It works with every kind of model.
- **Finer settings** for LightGBM, XGBoost and the random forest, in a part of the form that stays shut until you need it. The usual values are what the app did before, so the same training gives the same model.
- **A search looks where it fits your table:** its ranges follow the number of rows and columns, and forecasts also try how far to look back.
- **A search can end when nothing gets better,** after as many trials as you say (`--no-better 30`).
- **Categories that no row has:** keep the full list of a data dictionary, also the categories that are missing in your table. You choose what a model does when it meets one: answer between its neighbours, like the average, the same as another category, or refuse. Runs, reports, live models, exports, charts and assistants follow the list. See [the guide](https://gravelaw.github.io/ithax-ml/data/columns/#categories-that-no-row-has).
- **Names from a file or a pasted list** show every difference from the names you have before anything changes.
- **Likely classes:** a model for outcomes can name every class that is still likely, so that they hold the real one for 9 in 10 rows of each class. Under "More" on the Model page, or `--answer-range 90`.
- **The cheapest answer also for three or more classes,** when you choose by a score with costs.
- **Score and speed:** a picture of the trials by their seconds, and a search can take the fastest one that is about as good as the best (`--prefer fast`).
- **The best trials of a search together:** up to ten of one kind of model answer as one, each with a learned share (`--together 5`).
- **"Would more rows help?"** on each run, and `ithax-ml more-rows 1`: the model learns again from parts of its rows, and a sentence says whether collecting more is worth it.
- **A search can begin with the best settings of an earlier run** (`--start-from 12`), also one about another table.
- **Rules that answers must meet:** say what you know beforehand, such as that nobody under 18 gets a loan. Every run of the table is checked against it, and so is a model before it goes to production. On the page of a run, or `ithax-ml answer-rules 1`.
- **Two settings in one picture:** where the good trials of a search lie. All trials can be saved as a CSV file.
- **Comparing many runs:** a difference is only called clear when it holds for all compared runs together. Say how small a difference still matters (`--matters 0.01`), and smaller ones are named as such.
- **The best value at the edge of its range** is now also named on the command line and to assistants.
- **A model can answer over HTTPS:** `ithax-ml serve` takes `--certificate` and `--certificate-key`. For other computers it warns when it answers without: see [For other computers](https://gravelaw.github.io/ithax-ml/use/serve/#for-other-computers).
- **Assistants put charts and forecasts into the report.** The page draws them when you open it. In Python: `p.add_to_report("", "forecast", table="sales", run="0003")`.
- **Assistants can choose the groups** of a survival table and how sure a sample size has to be, and read shorter descriptions of the tools, which leaves more room for your questions.
- **Rename a project** with everything in it: press its name at the top left, or `ithax-ml rename NEW -p OLD`, or ask your assistant. Its folder gets the name too.

**Repaired**

- **Outcomes of rows that were asked about again,** such as every customer each month, went to the newest answer instead of the one they belong to. So the accuracy under Watch was wrong, and "Train again" could learn wrong outcomes. An outcome now counts only for an answer from before it, and `--asked-on` says which day is meant: see [Say what really happened](https://gravelaw.github.io/ithax-ml/use/watch/#say-what-really-happened).
- **Customers who come back** with other values can be learned from again. All rows of one id then stay on one side of the split.
- **Fewer false alerts:** a model whose validation was lucky no longer counts as worse in use.
- **Watch stays fast** when outcomes arrive one by one over HTTP.
- **Prediction ids** of a stream no longer come again after a new start.
- **`ithax-ml steps` can add** (`--add`) instead of replacing all steps, and names the steps that a replacement takes away.
- **Security:** folders that repeat a report, projects behind links, the project's own Python code, workbooks and the first page in the browser are checked more strictly.
- **A list to check** from the command line and from Python is an Excel file now, as in the app, because a spreadsheet can run texts in a CSV file as formulas. For CSV, add `--kind csv`. The answer says if there are such texts.
- **"The table the model gets"** opened with an error for groups and unusual rows if the table had a step in Python.
- **An assistant finds its tests again:** with "Results only", the list of tests now gives their number, so that it can run one again, and the p-values of its own tests where the rules of the project allow it.
- **The command that allows a table** for assistants kept only the new table. It now names those you allowed before as well.
- **Assistants combining tables** hear when a setting, also one inside a group, has a name that does not exist, instead of an answer without it, and get the names of the new columns, which an equation needs. You are no longer asked about a summary or an equation that can't work.
- **Assistants adding a category that no row has** keep the names of the others, and hear at once when a rule can't work. In a table or a chart with such categories they hear only how many there are.
- **"Answer like another category"** needs one with rows. Before, the usual rule took its place without a word.
- **A table that was removed and imported again,** or replaced by a newer file, has its old test rows locked. Setting test rows aside anew now says how many of the old ones models learn from after that, also on the command line, in Python and to assistants. With the same file and settings they stay the same rows.
- **Names of columns that the app makes from a label,** such as `ever_<label>_drug`, follow the same rules for assistants as the label itself. Give such a column another name, and an assistant can use it.
- **Models towards a closed column** are now refused for assistants: making one, and reading its results, predictions and forecasts. The list of runs still shows their scores. You can work with them as before.
- **Your own summary under Combine tables** is no longer said to calculate with a column that only chooses its rows. The page also says when a summary is left out because the added table has one row for each match.
- **Rules of a table** are told to assistants without the values you typed, unless the project sends rows.
- **A data contract drafted by an assistant** is complete enough to use: long ones are no longer cut off, and a rule or a list that can't be sent is left out as a whole. The contract says how many are missing. `ithax-ml contract TABLE` gives you all of it.
- **An assistant that writes predictions to a file** now hears the names of all its columns, also those with the chance, the place in a list and the reasons.
- **A run of several models** is read by assistants in half the space, so that more room is left for your questions.
- **Advice to assistants that led nowhere:** after a query with "Results only", when a report file exists already, and when past forecasts can't be shown.
- **`ithax-ml mcp --setup` with a folder that doesn't exist** printed a text that could not work. It now says which folder is missing.
- **Combining with a table called "other"** and one more table stopped with "There is no column". It works now.
- **Replacing a table by its file** says so in fewer words.
- **File names with signs such as `+`, `(`, `&` or `ä`** can be added from the command line and Python: `sales (1).csv` becomes the table `sales_1`. The app uses the same names. A folder for a new project can have such signs, too, and `ithax-ml create` takes `--name`.
- **A file no longer replaces the table of another file** when both names come out the same, such as `sales_2024.csv` and `sales.2024.csv`. The command line and Python stop and ask for a name. Adding the same file again still updates its table.
- **Several files at once:** all names are checked before the first file is added. `--look` shows the names that the tables would get, and says when one can't be used or would replace a table.
- **The same file twice in one table:** the message now says to leave one out, instead of a way that counts its rows twice.

**Do again**

- **You add outcomes for a model that is asked about the same ids again and again:** the accuracy is right as soon as you open Watch. Add the outcomes that it names as not used once more, with `--asked-on`. If you trained such a model with "Train again" or `model renew`, train it again from the last version before that.
- **You added files from the command line or Python whose names differ only in a dot and `_`, or after 64 letters:** the last one replaced the others without a question. Look at `ithax-ml log`, and add the missing ones with `--name`.
- **Your workspace has a link to a project in another folder:** the app names it at the start and no longer opens it. Start with `--root` and that folder.

## 0.2.0b4

Update with `uv tool upgrade ithax-ml`, then read **Do again** below. Ten reviewers tried the whole app and looked for ways to break in, and three more checked what they found. This version repairs what they found.

**New**

- **The import points out text that looks like something else:** codes such as `NA` that would become blanks, `1E5` and `3.10` that would become numbers, and dates written in several ways.
- **Large tables with many fixes** are worked out in a program of their own. If the memory ends, the app stays open and says so.
- **A list of names on a phone** keeps the name in sight when you move sideways, and never takes more than 40% of the width.

**Repaired**

- **Security:** what assistants can reach, how the browser signs in, what a model service answers, and what a project from somebody else can make the app read are checked more strictly. Assistants need your yes in more cases: see [AI assistants](https://gravelaw.github.io/ithax-ml/assistants/#what-it-has-to-ask-you).
- **Score ranges:** a score of 1, or close to it, had a range without any width and could be called "clearly better" with few rows. It now gets a range that fits its number of rows.
- **Regressions with groups of rows** (`cluster`) were too sure of their averages, comparisons and odds when there were few groups.
- **Training broke off** when a blank date was estimated from another column, and when SMOTE met parts of a date.
- **The same training gives the same model again** when a text column is taken apart into pieces.
- **An exported model** could, rarely and on Windows, say "NOT identical" although only the last digits differed. `run.py` now accepts that, up to a billionth, and says so.
- **New files with `3.0` for a whole number,** as pandas writes it, can be predicted.
- **A version can be rolled back** after the files of version 1 were deleted. Outcomes also reach the version that answered, after another one went live.
- **Two people or programs at one table:** a fix no longer disappears when both save. The second one is told.
- **One project that can't be read** no longer keeps the app from starting. A full disk or a folder without write access is named as such.
- **"Do it again"** says when codes lose their leading zeros in the new file.
- **Tests on values that are all the same** gave p-values out of rounding. They now say that there is nothing to compare.
- **Charts:** contour lines stay with the rows when one value is far away, headings say when small groups were left out, and months without rows are named.
- **Commands:** `pipeline status` ends with 5 when the last run failed. `stream` doesn't write into a file that isn't its own.
- An old link to a table or run that is gone says so.

**Do again**

- **You compared models or versions by a test score close to 1, with fewer than a few hundred test rows:** look at the range again.
- **You ran a regression with groups of rows:** run it again, above all with fewer than 20 groups.
- **You imported a table with a code `NA`,** such as Namibia or North America: add the file again and read the note.
- **You trained trees or a forest on text taken apart into pieces:** train again, so that the result can be repeated.
- **You used `if_else` on a column with blanks:** blanks went to the last value. Look at the note in the formula and add `is_missing` where that is wrong.

## 0.2.0b3

Update with `uv tool upgrade ithax-ml`, then read **Do again** below: two faults of 0.2.0b2 could give a wrong result without a word.

**New**

- **More sources:** tables from Oracle, InfluxDB 3 and folders with Delta Lake tables, there also as they were at an earlier version.
- **One SQL query over databases and the project:** tables of several databases beside those of the project. Only the columns and rows it needs are sent, and the page shows what came from where.
- **CatBoost models** for numbers, classes and forecasts, with search, stack, reasons for an answer, export and live models. They often suit tables with labels, such as towns or products. An optional part: `uv tool install "ithax-ml[catboost]"`.
- **More ways to find unusual rows:** ECOD, HBOS, Gaussian mixture and MCD, from the library PyOD. "Which method fits?" helps to choose, and a chart shows what stands out in each row, for every method. An optional part: `uv tool install "ithax-ml[pyod]"`.
- **Columns from earlier rows** of the same patient, shop or machine: the last value, an average of the last few, the change, and how long ago. Only what came before a row counts, for new rows too.
- **Compare a number within its group,** such as a value with the average of its hospital, and see the change against a base column, as a difference or in percent.
- **Clean by pointing:** "Choose these rows" beside a picture keeps, removes or fixes the rows you clicked on. "Correct one value…" changes one cell, with your reason in the log.
- **Texts:** replace a part or a pattern, split a column, put columns together, repair broken letters (`SÃ£o` becomes `São`), all without a formula.
- **Repeated rows and the same person twice:** choose which row stays and what it takes from the others. Pairs of nearly equal rows stand side by side, and a split keeps the same person together.
- **Lists in Parquet and JSON files** can be imported, and get a row or a column for each entry.
- **Swap rows and columns** on "Combine tables", and order or leave out columns on "Clean this table".
- **Formulas:** `distance_km` between two places, and `part`, `part_by`, `rest`, `cut`, `inside`, `number_in`, `join`, `join_all` and `entry` for texts and lists.
- **More questions on Explore:** is a share different, which of two versions is better (A/B test), how many rows do I need, does it rise or fall from step to step, do raters agree, and what does a survey say about everybody. Search them by their words or by the name of a test, such as t-test.
- **Tests that hold more equal:** compare all groups with one control, hold a value from before or up to 10 other columns equal, and ask whether a difference is small enough to ignore. Regressions also take counts, steps in an order and rows that resemble each other.
- **Charts go by their usual names,** such as clustermap or violin plot, and are chosen from small pictures. New: pie, doughnut, maps on your own file of borders, and notes on a chart.
- **Model names begin with their library,** such as "LightGBM - Random forest". "Ithax-ML" in front means that the app calculates the model with code of its own. The short names in commands and Python stay.
- **Steadier reasons for an answer (SHAP values)** for support vector machines, neural networks and stacks. A chart of them takes about twice as long.

**Repaired**

- A file with the word "none" in two or more text columns can be added again. 0.2.0b2 refused it with "projections contained duplicate output name".
- Tables matched by dates with a time zone compared what the clock showed, not the moment. In the night when the clocks go back, a row could get a value from up to an hour later, and lengths of time over a change of the clocks were an hour off.
- Setting the last rows aside by such a date had the same fault. Now the whole hour stays in one part.
- "Do two things go together?" took codes that you had called labels, such as 1 to 3 for a site, for amounts and gave a correlation. Now it names the question that compares groups.
- The note on rows that were added again under new numbers left out columns with a few labels when it compared rows.
- **Models and projects from other people** are checked more strictly before they are used. Until you have updated, use only files from people you trust.
- Version and chapter numbers such as 1.2.3 were read as dates. They stay as they are written.
- A drawn network that learns with Muon could stop on Windows with "The process ended unexpectedly", on computers with an Intel Xeon processor from 2023 or newer. Finished models are right.
- After you removed another table, the first press on "Save" could say that the project was changed somewhere else.
- Labels on Explore, such as "Compare with", broke in the middle of a word.

**Do again**

- **You combined tables by dates with a time zone in 0.2.0b2:** combine them again, and train again what learned from them. Dates without a time zone were right.
- **You set the last rows aside by such a date,** and the table has rows from the night when the clocks go back: set them aside again and train again.
- **You asked "Do two things go together?" with a column of codes that you had called labels:** ask "Is a difference real?" instead.
- **You tested two labels with two values each, with few rows:** the app used to change to Fisher's exact test by itself. It now keeps chi-squared and warns you. Choose the exact test if you want it.
- **You ran a regression with a label that has a single row, or lies in one cluster only:** its p-value could be far too small. Run it again; such labels are now left out and named.
- **You added a file with version or chapter numbers,** and their column has the type Date: add the file again.
- **You want the steadier reasons** for a run from before: train it again. Earlier runs keep the reasons they had.

## 0.2.0b2

Update with `uv tool upgrade ithax-ml`, then read **Do again** below: some scores and test rows of the first beta need a second look.

**New**

- **Databases:** copy tables from PostgreSQL, TimescaleDB and ClickHouse, all rows or only what changed. Passwords stay in the password store of your system.
- **Pipelines** bring a finished table up to date, by hand or on a schedule: copy the sources, make the tables, check your rules. All tables are replaced or none, and you can go back.
- **Data types:** exact decimals for money, times of day, lengths of time, time zones and smaller numbers, also before a file is added. A date and a clock column can become one.
- **What a column means:** steps in an order, labels, amounts or counts. Charts, tests and new trainings follow it, with every kind of model.
- **Drawn networks:** a recommended start for your table, a range as the answer, a search over any setting, a look inside, and export as PyTorch or ONNX.
- **Counts over a time or a size,** such as visits in some days, can be predicted for one of it, with every kind of model.
- **Live models:** add a model file from another project, take a version out of use, start a model with the computer, and read a new file every day.
- **XGBoost comes with every installation.** The download grows by about 56 MB on Windows, 3 MB on a Mac and 270 MB on Linux.
- **Forecasts** say what a number of periods is in real time, such as "5 periods = 5 seconds".
- **Delete a project** under "Project settings and log" or with `ithax-ml delete`. You see first what goes.
- **Keep the test rows** of a file for its newer version, so that the scores of both can be compared.
- **Lists and tables with the keyboard:** one stop of the Tab key each, arrow keys inside, letters go to a name.
- **Reports:** save the pattern for other projects. Tables show the unit in the heading.
- **Docs:** a [site](https://gravelaw.github.io/ithax-ml/) with one short page for each task.

**Repaired**

- Locked test rows could be seen in another table with the same rows: in copies, queries, combined tables, newer files, and after "remove repeated rows" was undone. They are found there now, and a note says so where nobody can tell.
- An AI assistant could get the name of a very small group during "Do it again". It also hears new columns of a newer file only by place, such as "column 3", until you have seen their names.
- "Fix…" for repeated rows removed nothing beside a column with row numbers.
- Columns named "count", "rows" or "sum" stopped about twenty parts of the app.
- Rows are called copies only when there are far more than chance makes. Otherwise you get the number and decide.
- The app asks about columns that together give the target also when the target was cut, such as "at most 130 days".
- With Python 3.11, XGBoost could move against a direction that you set for a column. The app now says when this needs Python 3.12.

**Changed for programs**

- A request over HTTP that can't be read gets error 422, not 400.
- To bring in the record of a watched model from another computer, copy `use.secret.json` beside it as well.

**Do again**

- **Two tables hold the same rows,** such as a file and its newer version: set test rows aside again in the second, choose "Keep the test rows of" the first, and train again.
- **A formula, two dates or a query made what you predict,** and another table holds the same rows: set test rows aside again, then train again what learned from the other table.
- **A table may hold copies of rows,** also under different numbers such as a second patient number: remove repeated rows on the Data page, set test rows aside and train again. Do this also if you used "Fix…" beside a column with row numbers.
- **Your target was cut** at a highest or lowest value: look at the notes on the Data page. If a column gives the target away, leave it out and train again.
- **A column of clock times,** such as 16:55:52, was added as text: tables from before keep it so. Choose "Time of day" for it on the Data page, then train again if a model uses it.
- **You use Python 3.11 and trained XGBoost with a direction for a column,** aiming for the middle, for small errors in percent or for a level: train again with Python 3.12 or newer, or aim for the average.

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
