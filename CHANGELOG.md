# Changelog

What is new for people who use Ithax-ML, the newest version first. "Do again" says what to repeat after an update, because an older version gave a worse or a wrong answer.

A project made with one version opens in every later one. It may not open in an earlier one, and the app then says so.

## 0.2.0b6 (soon)

**New**

- **Dumbbell charts for the groups you choose:** pick both under **First dot** and **Second dot**, or with `--dots shop phone`. Both values stand beside their dots, and pointing at a row tells the difference.
- **Colours and names in a legend stay:** what you choose under **Adjust** belongs to the group, and is kept when you save a chart or put it on a dashboard. This holds for every kind of chart.
- **Put results into the report from the command line:** `--add` after a test, `describe`, `importance` or `chart`.
- **Score a table of the project by its name:** `ithax-ml score --run 1 --in customers --out scored.csv`.
- **Set one check aside, not all:** `ithax-ml model promote churn@4 --waive-check "final evaluation"`. With `--from 3`, nothing changes if another version went live meanwhile.
- **A service for other computers starts by itself too:** `ithax-ml model autostart` takes `--host`, `--certificate` and `--certificate-key`, and says how to make the key.
- **`ithax-ml tables`** lists the tables of a project and takes one out with `--remove`. It says first what uses the table. The files stay until you free up the space.
- **Say how long a record is kept:** `ithax-ml live --model churn --keep 90`.
- **Help that begins with what you want to do,** and a mistyped command names the nearest one.
- **Shorter words in Project settings and log:** the page says what a tick does and when nothing is ticked in a table. The audit log, also an old one, speaks as the pages do and tells only what changed in the settings for assistants. `ithax-ml log` says the same.

**Repaired**

- A missing or broken file ends a command with a sentence and exit code 3, an output that cannot be written with 9, and `--json` always prints JSON, also for wrong usage.
- `clean` says what it found in sentences, each with its step.
- After `model renew`, `train` goes on with your own table. It also says which table it learned from.
- The same `--run-key` with other options works the answers out anew.
- A pipeline says when its file has new or missing columns.
- `p.predict` takes a registered name such as `"churn@2"`, and says how many of the rows taught the model.
- A model for the order within lists gives the right places when rows are left out. A stream gives no places, because it doesn't get whole lists.
- Large ids keep one type in all answers of a service.
- `/openapi.json` works for forecasts with columns that are known ahead.
- A connection that never ends its request no longer keeps others out.
- Assistants get years and months, pairs of columns, the terms of a regression and the parts of a change, which were left out before. Commands that they tell you can be copied as they are.
- Assistants ask before they take away rules and steps that you made, and before they set rules that answers must meet.
- `--out` no longer writes over a file that Ithax-ML did not make, unless you add `--replace`.
- Two projects with a model of the same name get services with different names.
- `model renew` with the same rows again makes no second version of the same model.
- A port that is in use, a password without a window to type it in, and a command stopped with Ctrl+C end with a sentence and an exit code of their own.
- A stream leaves out empty lines, and refuses a model whose columns have the names it needs for itself.
- Commands understand the words of the app, such as `average`, `total` and "Bar chart". `mean`, `sum` and `bars` still work.
- `/openapi.json` describes the key and the likely label. `/metrics` names the version of the model.
- A packaged model keeps its version number on the other computer.
- **Security:** files that should stay on your computer are kept out of git more completely.
- Commands that a message tells you to type have every name in quotes that needs them.
- Setting test rows aside by time works with a date that a step made, such as the one that **Clean** offers for dates written as text. It stopped with a `KeyError`.
- A model whose rows were split by such a date can learn again from new rows (`model renew`). It asked for a column that no file has.
- The note on such dates at the import names the way they are written, as **Clean** does. It said "written in several ways" also when all were written in one way.
- A target divided by time or area ("count over") hides its own answer no longer: with a table that **Combine tables** summarized, columns from the same rows, such as the total amount beside the number of claims, were used as inputs. They and the count itself are also no longer named as weak spots.
- Dates written as `2024/01/31 10:00` are read as dates with a time. They stayed text.
- A file is asked about when its first line looks like data although all columns hold text, as in a log, and when the names stand in the second row, below names such as `X1`, `X2`.
- **Does it rise or fall over time?** says at once that there are too many periods, not after minutes. It no longer says "less than two full seasons" when some months never have a value.
- Averages, boxes, grouped bars, distributions and **Summarize** say that each row counts once when the table has weights. The count table with insured time or another exposure no longer says that this column is not used.
- Averages and boxes of more than 30 groups say that their sentence is about the 30 groups with the most rows. It sounded as if it spoke for all.
- The question which rows belong together asks about the school and not the class inside it, and no longer takes the sorted number of a school for a time.
- A survey whose rounds are both compared and used as layers gets a warning when the same units were asked in each: the range was far too wide.
- When only a column of free text is left to train on, the message says so and what to do. `measures` are refused when nothing is summarized. They were left out without a word.
- Two versions compared on a table that holds locked test rows under other row numbers, such as the same rows imported again: those rows stay out now. Most of them were scored.
- **Combine tables** with a table's own earlier rows, matched by two different columns such as sender and receiver, names the two columns and says why the other rows stay blank. Several spans in `back` get a message in words.
- A combined table whose summaries only use what came before each row no longer warns that they carry information from the test rows.
- Copies are found beside a first column without a name whose numbers start again.
- Tables with thousands of columns of numbers are usable: adding a CSV file with 8,000 of them takes seconds and a tenth of the memory, and setting test rows aside, keeping only the most useful columns and training finish. With more than 500 columns in a model, each is shuffled once to see what the model relies on, and the 500 that matter most five times more.
- A formula with `if(...)`, as in a spreadsheet, is told to use `if_else`. A column of account or bank codes that a model leaves out is called codes, not free text.
- Two versions compared on a file: locked test rows of both stay out and are counted, as in a table of the project. A row is a test row when its id, its date and all its inputs are the same, so a customer who comes back is scored. Without an id, the date, the inputs and the outcome decide.
- A file with a row of units below the names is asked about once, when it is new, and the message says how to read it. Updating a table never asks about names that it has already.
- Two versions compared on a table that holds only locked test rows: the message says so. It said that no row had an outcome.
- Rows from `p.frame()` can be added again, also from a Parquet file. That stopped with a `DuplicateError`. Their `__row` is called `x__row`, and is left out of models as other row numbers are.

**Do again**

- Scripts that read exit codes: a version that was taken out of use now gives 4, not 3, and a version that changed meanwhile gives 8.
- A service of a model on Windows: take it away before you install it anew, because its name is another one now. On Linux an installed service keeps its name.
- Scripts that write with `--out` over a file from elsewhere: add `--replace`.
- Lists that a stream scored: score them as a file, if you used the places.
- Models of a count over time or area ("count over") on a table from **Combine tables** with several summaries: train them again. Their scores were too good if one of the other summaries was an input.
- Averages or boxes of more than 30 groups that you have quoted: read the sentence again.
- Versions that you compared on a table with test rows of another one, or on a file that holds test rows: compare them again.

## 0.2.0b5

Update with `uv tool upgrade ithax-ml`, then read **Do again** below. The most important repair: outcomes of customers whom a model scores again and again now go to the right answer.

**New: tables**

- **Combine tables, all in one picture:** a note beside each added table says what needs a look, how many rows match and what you can do about it. **Details** opens the rest. The picture keeps its height when you add tables.
- **Summaries in one line per column:** the app suggests what fits each column, and a menu has the others. New are percentiles, the middle half, range, share above or below a limit, ever and never, days between, and how many values there are. First, last, change and trend also work without matching by time.
- **Your own summary in SQL,** checked while you type, and **a new column from an equation** on the combined table, such as `last_weight / height ** 2`. Updates, pipelines and predictions work the equation out again. An assistant can propose both, and you say yes before anything is saved.
- **Summarize one table:** one row for each value, range of a number or step of time, such as each machine and 15 minutes. Under Combine tables, with `ithax-ml group-by`, or in Python: see [Summarize one table](https://gravelaw.github.io/ithax-ml/data/summarize/).
- **Categories that no row has:** keep the full list of a data dictionary, and choose what a model does when it meets a category that your table lacks. See [the guide](https://gravelaw.github.io/ithax-ml/data/columns/#categories-that-no-row-has).
- **Names from a file or a pasted list** show every difference from the names you have before anything changes.

**New: models**

- **A model you can read:** LightGBM and XGBoost can learn one curve per column (`curves=yes`). The page draws the whole model and names the pairs of columns that act together. `ithax-ml curves 1` prints it.
- **Order within lists:** which horse of a race, which product of a search comes first? Name the column with the lists under "Put rows in order within lists" (`--within race`). Predictions tell the place of each row.
- **Rules that answers must meet,** such as that nobody under 18 gets a loan. Every run of the table is checked, and so is a model before it goes to production (`ithax-ml answer-rules 1`).
- **"Would more rows help?"** on each run, or `ithax-ml more-rows 1`: a sentence says whether collecting more is worth it.
- **Likely classes:** a model for outcomes can name every class that is still likely, so that they hold the real one for 9 in 10 rows of each class (`--answer-range 90`). **The cheapest answer** also works for three or more classes.
- **Better searches:** the ranges follow the size of your table. A search can begin with an earlier run (`--start-from 12`), end when nothing gets better (`--no-better 30`), take the fastest of the good trials (`--prefer fast`) or let the best ones answer together (`--together 5`). Two new pictures show score against speed, and two settings at once. All trials can be saved as a CSV file.
- **Finer settings** for LightGBM, XGBoost and the random forest. Ridge and logistic regression, and ridge forecasts, can leave out weak columns ("Drop columns"). The usual values are the same as before.
- **Comparing many runs:** a difference is only called clear when it holds for all compared runs together. Say how small a difference still matters with `--matters 0.01`.

**New: the app and assistants**

- **Rename a project** with everything in it: press its name at the top left, use `ithax-ml rename NEW -p OLD`, or ask your assistant. Its folder gets the name too.
- **Long pages** have a bar at the top with a link to each part and **Fold all**. A click anywhere on a heading folds its part, and one line says what is in it. On a large monitor, Combine tables shows choices and result beside each other.
- **A model can answer over HTTPS:** `ithax-ml serve` takes `--certificate` and `--certificate-key`. It warns when it answers other computers without: see [For other computers](https://gravelaw.github.io/ithax-ml/use/serve/#for-other-computers).
- **Assistants** can put charts and forecasts into the report, choose the groups of a survival table and how sure a sample size has to be, and read the curves of a model. Their tools and answers take less room, which leaves more for your questions.

**Repaired**

- **Outcomes of rows that were asked about again,** such as every customer each month, went to the newest answer instead of the one they belong to. So the accuracy under Watch was wrong, and "Train again" could learn wrong outcomes. An outcome now counts only for an answer from before it, and `--asked-on` says which day is meant: see [Say what really happened](https://gravelaw.github.io/ithax-ml/use/watch/#say-what-really-happened).
- **Customers who come back** with other values can be learned from again. All rows of one id stay on one side of the split.
- **Watch:** a model whose validation was lucky no longer counts as worse in use, and the page stays fast when outcomes arrive one by one over HTTP. Prediction ids of a stream no longer come again after a new start.
- **Security:** what assistants can reach, projects from somebody else, folders that repeat a report, projects behind links, a project's own Python code, workbooks and the first page in the browser are checked more strictly.
- **Closed columns:** assistants can no longer make models that predict a column you closed, or read the results, predictions and forecasts of such models. They still see their scores in the list of runs. Closing a column also closes those that have its name in theirs. You can work with all of them as before.
- **Values typed into the rules of a table** are no longer told to assistants, unless the project sends rows.
- **A data contract drafted by an assistant** is no longer cut off when it is long. A rule or list that can't be sent is left out as a whole, and the contract says how many are missing.
- **A file no longer replaces the table of another file** when both names come out the same, such as `sales_2024.csv` and `sales.2024.csv`. The command line and Python stop and ask for a name. Adding the same file again still updates its table.
- **File names with signs such as `+`, `(`, `&` or `ä`** can be added from the command line and Python: `sales (1).csv` becomes the table `sales_1`, as in the app. With several files, all names are checked before the first is added, and `--look` shows them. `ithax-ml create` takes `--name`.
- **The same file twice in one table:** the message now says to leave one out, instead of a way that counts its rows twice.
- **Old test rows** stay locked when a table is removed and imported again, or replaced by a newer file. Setting test rows aside anew says how many of the old ones models learn from after that.
- **`ithax-ml steps` can add** (`--add`) instead of replacing all steps, and names the steps that a replacement takes away.
- **A list to check** from the command line and from Python is an Excel file now, as in the app, because a spreadsheet can run texts in a CSV file as formulas. For CSV, add `--kind csv`.
- **Combining with a table called "other"** and one more table stopped with "There is no column".
- **"The table the model gets"** opened with an error for groups and unusual rows if the table had a step in Python.
- **The best value at the edge of its range** is also named on the command line and to assistants.
- **Assistants** hear when a setting has a name that does not exist, get the names of new columns and of all columns in a prediction file, find their tests again, and keep the names of the other categories when they add one. The command that allows a table for them names those you allowed before as well. `ithax-ml mcp --setup` says which folder is missing.

**Do again**

- **Your model scores the same ids again and again, such as every customer each month:** the accuracy is right as soon as you open Watch. It names the outcomes that it could not place. Add those once more and say which day they belong to, with `--asked-on 2025-01-31`.
- **You renewed such a model with those outcomes,** by "Train again" or `ithax-ml model renew`: it may have learned wrong ones. Train it again from the last version before that.
- **An assistant drafted a data contract for you:** it can lack rules or end in the middle. Print all of it with `ithax-ml contract TABLE` and use that one.
- **You added files from the command line or Python whose names differ only in a dot and `_`, or after 64 letters:** the last one replaced the others without a question. Look at `ithax-ml log`, and add the missing ones with `--name`.
- **You put the same file twice into one table:** its rows count twice. Add it again with one of them.
- **Your workspace has a link to a project in another folder:** the app names it at the start and no longer opens it. Start with `--root` and that folder.

**Known limits**

- Nobody has used the app by hand on a Mac yet. Automatic checks install it there and try the main steps.
- Assistants were tried by calling their tools, not in a live chat with Claude Desktop.
- All optional parts installed together were not tried on Windows.
- Windows on ARM is not supported yet.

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
