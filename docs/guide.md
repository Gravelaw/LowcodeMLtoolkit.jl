# Guide by role

Every task below works from the command line, from Python, or both. Most also work in the browser: `ithax-ml ui folder`. The examples use the Titanic file from the [README](../README.md).

Three ideas apply everywhere:

- **A project is a folder.** `project.toml` holds your decisions. Imported data and runs never change after they are made.
- **Your file is copied.** The original can move or change without breaking the project.
- **Test rows stay out of sight.** After `split`, profiles, charts and tests use only the development rows. Each result says which rows it used. This also holds for a copy of the table, for the same file added again, and after you split another table. In a joined table, a saved query and a newer version of the file, the app finds the test rows by their values and leaves them out there too. For a newer file it says how many it found: "190 of its 200 test rows were found and are locked. Rows with changed values are not recognised." If a table was made from the same file and its values were changed so much that the rows cannot be told apart, its target column is hidden until you make the table again. If a query from before the split gave the target another name or calculated with it, and the rows cannot be found, Explore waits: the overview, charts, tests, groups and what stands out ask you once, "May it be explored with test rows?" (`--even-so` on the command line, `p.may_explore(table)` in Python). AI assistants are refused until then. Your answer counts for all of Explore, and a note stays beside every result. You can still save the table as a file, which says the same. Best make the table again. When you set test rows aside in two tables that share rows, each leaves out those of the other on Explore too. Totals and averages that were made before the split can still include test rows, and the result says so. They also stay locked after their table got other rows or was removed, wherever the same rows come back. That ends when you set test rows aside again in newer rows of the same table, or when you delete the files of the old one under "Free up disk space". If the app cannot tell which rows were test rows, it says so. A run that was scored on test rows that are open now keeps its score and says so.

| Page | What you do there |
| --- | --- |
| Data | Import, query with SQL, clean up, set types and uses, set test rows aside |
| Explore | Summaries, charts, statistical tests, why a number changed, groups of similar rows, unusual rows |
| Model | Train, compare, score the test rows once, register, export |
| Deploy | Predict, check drift, watch a model in use, promote, roll back, copy commands |
| Report | Collect findings and save them as one HTML file |

**No file at hand?** On the page of an empty workspace, press "Try it with practice data". It opens a project with 3,000 made-up customers of a shop and their 9,000 orders, the same on every computer. Nothing is downloaded. About one in seven customers has left, and the question is who will be next. Two columns help with that, others do not, some ages are blank, and `closing_fee` is only known once a customer has left: the app asks you about it when you choose what to predict. `ithax-ml practice` and `lc.practice()` make the same project, or open it if it is there. To remove it, delete its folder `practice`.

```
ithax-ml practice
cd practice
ithax-ml overview customers                       # what stands out
ithax-ml roles customers left=target closing_fee=ignore
ithax-ml split customers
ithax-ml train lightgbm
```

**Before a model can learn**, press "Choose what to predict…" on the Data page, in step 3. Three short steps follow: the column to predict, the columns to learn from, and the test rows. The second step names columns that may give the answer away or hold nothing, and asks which whole numbers are codes, such as 1 = north, 2 = east. You can come back and change each step.

The strip on top shows the rows to learn from and the locked test rows. Its "Next" link names the next step.

Add `--json` to any command to get the full result for a script.

**Which table is which.** The menu lists the tables of the project. The table that the page is about is highlighted, on Data, Explore and Model. Below a name stands what uses the table: "Explore" opens it, "model" and "test rows" mean that new models learn from it, and "live model" that a model in use has learned from it. Press these words for the details and links. A table made from another one stands below it, and "from" names the source where the place in the list does not show it. While a job works on a table, a word such as "Training" takes the place of its number of rows. With 15 tables or more, a field above the list searches their names.

**Room for what you look at.** Drag the edge of the menu, of the settings, or of the side panes of the network builder to make them wider or narrower. Large tables, diagrams, charts and the query have a short bar at their lower edge: drag it to make them higher or lower. With the Tab key on an edge, the arrow keys do the same. A double click, or Enter, brings back the usual size, and this browser remembers yours. "Full screen" gives the whole screen to one table, diagram, chart or network, with the sentence about a chart, and Escape leads back.

**In a split window** the menu is a narrow line of icons at the side. Its second button opens the whole menu over the page, also with Ctrl+B, and Escape closes it. The settings stay beside the answer as long as there is room for both, then the answer stands below. What you have typed stays while you change the size of the window. On a large monitor, more charts stand beside each other.

**What stays and what is saved.** Changes in the list of columns are saved with "Save" or Ctrl+S. Until then they stay while you visit other pages, and Data has a dot in the menu. A form for a new model, a chart, a query or a combination of tables also stays as you left it until you reload the page. The browser asks before you close or reload the tab if changes, a query you have not run, a combination you have begun or a comment you are typing would be lost. Every query you run is listed under "Saved and recent". Escape closes a dialog, and going back leaves its page; if you filled something in, do it twice.

**The report.** "Add to report" keeps a result with its notes and cautions, and a zoomed chart with its range. Under each result you can read which table and file it came from, how many rows that table had and which cleaning steps it had been through. When a table gets a new file later, "Data and tests" at the end lists the earlier one too, with the results that came from it. Folded tables and code are printed in full. If the table has changed since, a line says so. The title, the summary and your comments are saved when you leave the box. "Up" and "Down" change the order, and "Remove" can be undone. If someone changed the same words in another window, you are told and nothing is lost. "Save as HTML" makes one file that opens in any browser without the internet, and prints to PDF.

The same file comes from the command line and from Python:

```
ithax-ml report                                   # what is in it
ithax-ml report --order 2,1,3 --out march.html
```

```python
p.add_to_report("Income by left", "compare_groups", table="people", value="income", group="left")
p.report("march.html", title="March", summary="People who left earn less.")
```

**What this file holds.** Before a report or a dashboard is saved, a window says what it gives away: "age against income: 600 single rows with 2 values each" or "By branch: 1 group with fewer than 5 rows (island: 3)". Beside each is one choice. If you change nothing, the values of single rows and the numbers of small groups are left out, together with those of other groups from which they could be worked out. A picture of single rows keeps its marks, so their place can still be read roughly. A picture of small groups is left out. Under "More choices" you set the smallest group (5, from 3 to 20) and can leave out the text of cleaning steps and SQL. Where a column of the table has the use Group, people are counted, not rows. The choices stay with the project, and the file states them at its end. Your own title, summary and comments are not checked, so nobody can call a file anonymous because of this list.

```
ithax-ml report --out march.html --single-rows hide --small-groups hide
```

The file is refused as long as a result has no choice, so a report that is made every night never gives away something new unseen. In Python: `p.report("march.html", single_rows="hide", small_groups="hide", smallest=5, steps="keep", sql="keep")`. An assistant is told what a file holds, and only you can choose.

**Figures, tables and numbers.** Every picture and table of a report has a number and a caption. "Change" beside a caption puts your own sentence there, and "Use the program's caption" takes it back. For people who cannot see a picture, its description names the kind, the columns, the number of rows and the sentence about it. "Numbers in the file" is "Plain" or "As in a paper". A paper gets "12 of 48 (25%)", "mean (SD)", ranges in one column, and p-values with two digits, from "P < 0.001". Below 20 rows, both show the count beside a percentage. The command is `ithax-ml report --style paper`, and in Python `p.report(style="paper")`.

**Your own words.** "Add…" between two results adds a heading or a text. A text knows `**bold**`, lists and links; anything else stays as you typed it. "Insert number" takes in a number of a result, such as an average or a p-value. It then follows its result, so it cannot become wrong unseen. If you remove the result, the text says "number removed". A text without inserted numbers, a comment and the summary get the line "Written before the last update" when results changed after them. "Still right" takes it away.

**New numbers.** A result whose table has changed offers "Update". It is worked out again, and the new one appears beside the old: "Average income west: 41,200, was 38,900. Same within chance." Then press "Take the new one" or "Keep the old one". Nothing changes before that. "Same within chance" compares the two ranges, and is left out where a result has none. A run is trained again on the present rows, once test rows are set aside for them. A forecast is trained again too, once its last periods are set aside. A picture that its own page made has no update; the result says why. Each repeated test counts in the list of tests. "Show the numbers from before an update" puts the old ones into the file.

```
ithax-ml report text "People who leave earn {1: estimate} less." --after 1
ithax-ml report numbers            # the names that a text can take in
ithax-ml report update             # work out again what has changed
ithax-ml report take               # or: keep
```

```python
r = p.report()
r.heading("Who leaves")
r.text("People who leave earn {1: estimate} less.")
r.update()
r.take()
```

**How this was done** stands at the end of the report: where the data came from, what was changed, blanks, rows set aside, tests, models and versions. Every sentence comes from a record of the project. What nobody recorded, such as how the rows were collected, stands there as a gap until you fill it in. "Change" sets the length, short or for a paper, and leaves parts out. Cautions and the number of tests always stay. In Python: `p.report().methods("paper", answers={"collected": "By phone"})`.

**For Word.** "More", "Copy for Word" on a result copies its sentence, picture and tables together. The tables have horizontal lines only.

**Saved files.** Each file that you save stays in the project, as it was, also when its tables are gone. "More", "Saved files" at the top of the page lists them. If an earlier file showed a group that the next one would hide, you are told.

**Several reports.** "More", "Copy this report" makes another one with the same results, for other readers. An update then shows in both; texts, order and choices are its own. "New empty report" begins one without results. A choice at the top changes between them.

**A folder to repeat it.** "More", "Folder to repeat it" makes a folder for a colleague: the report, the code of every result, the versions of all packages and the checksums of your files, without the data. Whoever has the same files gets every number again, and a different file is refused by its name:

```
ithax-ml report pack for-anna
ithax-ml repeat for-anna --files folder-with-the-files
```

Code of your own in the folder only runs after you have allowed it.

**The whole result of a run.** Under the sentence that says what a run is worth, "Add to report…" takes everything along: that sentence, the cautions, how it was tested, its scores beside the simple guess, the other runs, the columns it relies on and those that new rows need. Untick what you leave out; the cautions always stay. A run that is no better than a simple guess says so first. The test rows are not opened for it.

```
ithax-ml summary 3                 # read it here
ithax-ml summary 3 --add           # and put it in the report
```

In Python this is `p.summary(3, add=True)`.

**Cautions** have three levels: "Do not use yet", "Read with care" and "Good to know". The three that weigh most are in sight, and the others are folded.

A result that was added from the command line or Python shows its numbers. Its picture is drawn when somebody opens the Report page.

**The log** is on the page "Project settings and log". It says when a table was added, cleaned, combined or removed, when the purpose changed, and when a model was trained, used or tested on the locked rows. Cleaning steps are listed by their kind and the names of their columns, with the rows before and after. The log names columns, never values from your data.

**If the app stops**, a message at the top of every page says so. Work goes on when the app answers again. After a restart, open the new address that the app shows when it starts. It holds a private key. Your browser remembers the key, so links also work in other tabs, and it only goes to the app on your own computer.

## Working with charts

Every chart in the workbench works the same way.

| To do this | Mouse | Keys (after Tab to the chart) |
| --- | --- | --- |
| Read a value | Point at it | Arrow keys |
| Keep the value beside its mark, also in images | Click. Click again to take it away | Enter |
| Zoom into an area | Drag over it. A flat or narrow area changes one axis only | `+` and `-` |
| Zoom at the pointer | Ctrl and wheel. After a click on the chart, the wheel alone | |
| Move the part that is shown | Shift and drag, or press **Move** first | Shift and arrow keys |
| Read the notes on a chart | They stand on the chart | `N` goes from note to note |
| See everything again | Double-click, or **Reset zoom** | `0` |
| Hide or show a series | Click its name in the legend. Double-click shows only that one | Tab to the name, Enter |

On a touch screen, tap to read a value, tap it again to keep it, and use two fingers to zoom and move. In a chart with several lines one label names the value of each.

**Adjust** opens the settings: the range and name of each axis, logarithmic axes, colours, names in the legend, the order and number of bars, the size of dots and text, notes, and a title for images. "Use these colours and text for all charts" keeps your look in this browser.

**Notes on a chart.** Under Adjust, write a note and say where it stands: at one of the marks such as a bar or a country, at a point, along a line, or over a stretch such as March to May. Places are in the units of the axes, so a note stays at its value when you zoom. Notes are in images, in the report and on dashboards, and a saved chart keeps them. When new data no longer has the place of a note, the chart says so. A chart can have up to 20 notes.

**Download** saves an image (PNG), a drawing (SVG) or the numbers (Excel or CSV). **Copy** copies the picture, or the numbers while the table is shown.

A chart of a large table draws 2,000 of its points. Zoom in, and the workbench loads the rows of that area. Charts in the saved report also show their values and zoom.

## Data analyst

Start with `lc.create("study")`. The task is then `analysis` and you never meet a model.

```python
import lowcodeml as lc

p = lc.create("study")
p.add("titanic.csv", "passengers")
p.profile("passengers")
```

**Open a messy file.** The separator, the encoding and the column types are detected from every row. A file whose columns are set apart by spaces opens too. The word "none" is read as a blank; where it can be an answer, such as no other illness, a note counts the rows and says how to get it back. Results list what was guessed under `notes`.

**See a file before it is added.** "Add data…" shows the first eight rows of each file, with a list under each name that holds its type. Change a type there, or choose "leave out" for a column nobody needs. Where something is in doubt, such as a title above the names, a file without names or lines that are too short, a question stands above the rows, and nothing is added until you answer it. "Settings of the file" has the rest: separator, letters, quotes, lines to leave out. The rows of a large file are read from its start, middle and end, so the window opens at once.

```python
seen = p.look("titanic.csv", types={"ticket": "text"})
seen["questions"]                       # each with the setting that answers it
p.add("titanic.csv", types={"ticket": "text", "cabin": "leave_out"})
```

`ithax-ml add titanic.csv --look` prints the same, and `--type ticket=text` chooses a type. In Python and on the command line, a file with an open question is refused, and the message names the setting. Two doubts do not stop it there: whether the day or the month comes first, and whether a dot separates thousands. Until you choose a type, such dates stay text and the dot is the decimal mark. A note in the answer says so.

| Situation | Option |
| --- | --- |
| Title rows above the header | `header_row=3` |
| Names in two rows, such as 2023 above Q1 | `name_rows=2` |
| A row with units below the names | `skip_below=1` |
| Codes that an SPSS file marks as missing stay numbers | `missing_codes="keep"` |
| Names for the codes of a SAS file are in a file of their own | `catalog="names.sas7bcat"` |
| Another separator, quote or comment sign | `separator="|"`, `quote="'"`, `comment="#"` |
| One sheet of a workbook, table of a database or file in a zip | `sheet="March"` |
| Prices such as `$1,200.50` | column type `amount` |
| Prices such as `1.200,50` | column type `amount_comma` |
| Dates such as 03/04/2024 | column type `date_dmy` or `date_mdy` |
| A country code NA or the surname Null that is read as blank | write it in another way in the file, such as `NAM`; a note names the column |
| Dates in another form, such as 17.14.11 | a table step with `read_date(day, "yy.dd.mm")` |
| Times such as 12/31/2024 2:30 PM | `read_date(at, "mm/dd/yyyy hh:mi am")` |
| Weights such as 52 kg and 10 lb | a table step with `in_unit(weight, "kg")` |
| Prices in several currencies | `amount(price)` for the number and `extract(price, "([$€])")` for the sign |
| The date in one column, the time in another | a table step with `with_time(day, clock)` |
| Computer time, such as 1504210000000 | a table step with `from_unix(created_at)` |
| Several lists in one JSON file | `sheet="items"` |
| Next month's file with the same layout | `like="passengers"` reuses types, roles and steps, and compares the file with that table |
| Next month's file in the place of the old one | `p.again("sales", "march.xlsx")` also makes again what was made from the table, see below |

**Do it again with a new file.** The step "File" of a table has "Do it again with a new file…". First you see what differs in the file, and what was made from the table: tables, saved charts, dashboards, results of the report, test rows and models. Nothing is changed before you say so. Then the file takes the place of the old one, and everything is made again in the right order.

- The results go into a new report beside the old one, or in the place of the old ones, and each shows the number from before. Models are trained again only when you ask, with the same settings.
- A filter on the last month, week, quarter or year of a table moves along with the new rows. Any other date stays, also in SQL, and you are told where: dates such as `2026-02-01`, and conditions such as `month(day) = 2`, `monthname(day) = 'February'` or `strftime(day, '%m') = '02'`. A date written in another way, such as `20260201` or a month that comes from another table, is not recognised, so look at your own SQL once.
- Two things stop it with a question, and nothing is changed until you answer. A combination begins to repeat rows, for example because the new file has two rows per person: totals would double. It also stops when rows that were repeated before are repeated at least a fifth more often; when it is less, the result says so with both numbers. Or the file has a new numbered column, such as `visit_4` after `visit_1` to `visit_3`, and those were made into rows.
- When the usual value of a column is ten times as large or small as before, you are asked to check its unit.
- A survival model keeps the time that you chose. Where the program found the time, it finds it again, and you are told when it is another one. Forecasts, groups and searches for unusual rows are made again too.
- The new rows need new test rows, set aside in the same way. So scores from before and after come from different rows, and the runs are not ranked together. For a forecast every setting stays, such as the delay, the step, the range and the holidays. A table beside it that holds the same rows holds them back too: the answer names it, says how many rows it shows now, and which results of the report are older.
- If something cannot be made again, for example because a column is missing, no table is changed, and the message says which one stopped it. A result that cannot be asked again stays as it was, with the reason.
- After "Add data…" replaced a table, "Update everything…" does the same for all that still holds the old rows. It also finishes what was left when the program stopped right after the new tables were in place.

```
ithax-ml again sales march.xlsx --look
ithax-ml again sales march.xlsx --runs --title "March"
ithax-ml again visits april.csv --new-columns fold --accept-repeats
```

In Python: `p.look_again("sales", "march.xlsx")`, `p.again("sales", "march.xlsx", runs=True)` and `p.renewals("sales")` for what was made again so far. Without a file, `again` updates what is out of date. The command ends with code 4 when a model could not be trained again. An assistant asks you before it does this.

**Several parts in one go.** A workbook, a SQLite or DuckDB file and a zip can hold many tables. "Add data…" lists them to tick, and "Make one table" puts them under each other, with a column `from_file` that says where each row came from. Models leave that column out until you give it a use, because new rows come from other files. Each part is read with its own decimal mark: 1,5 in one file and 1,500 in another become 1.5 and 1500. If a file does not say which mark it uses, you are asked. For a folder that the app may read, there is "Use this folder as one table". Parts with other columns are named first, with those that are perhaps the same under another name, and so is a file that is there twice.

```python
p.add("year.xlsx", parts=True)                       # each sheet a table
p.add("year.xlsx", parts=["Jan", "Feb"], as_one=True)
p.add("sales/", as_one=True, files="*.csv", same={"Quantity": "Qty"}, differ="keep")
```

On the command line: `ithax-ml add year.xlsx --all-sheets --as-one`, `ithax-ml add sales/ --as-one --match "*.csv"`. Files packed as `.gz` are read directly.

**Paste a table.** "Paste a table…" in "Add data…" takes cells from Excel, a web page or a mail, up to 5 MB. Excel copies only the digits it shows, so choose the file itself when all of them matter.

**A report with a title and a total.** When the column names seem to stand further down, every way of adding a file asks before anything is imported. A last row that says "Total" or "Sum", with a number that is the sum of the rows above, is found on "Clean this table". The fix removes every row with that word, so the total of the next file goes too. When rows are scored, no row is removed, so a total there still gets a prediction.

**Different spellings and typing errors.** On "Clean this table", choose "Replace values…", tick a column and press "Find similar spellings". First come values that differ only in capitals, spaces, accents, punctuation or the order of words, such as `São Paulo` and `Sao Paulo`. Then come values that may be typing errors: one change from 5 letters on, two from 9. Swapped letters count as one change, and the common spelling needs ten times as many rows. Tick the groups that are the same, and change the name that stays if you like. None is ticked for you, because "hyperthyroidism" and "hypothyroidism" are also two changes apart. Values with different numbers, such as `visit 1` and `visit 2`, are never proposed.

**Formulas.** "Write a formula…" suggests columns and functions while you type. After a short pause it shows what the formula gives in the first rows, or says what is wrong. "Functions" lists all of them with an example from your table, such as `years_between(born, admitted)` for an age in full years, or `wave(month(day), 12)` so that December lies beside January. Under "Changes", "Change…" opens a saved formula again. On the command line, `ithax-ml formula people "years_between(born, admitted)"` tries one, and `ithax-ml formula people` lists the functions.

**Rules.** "Keep or remove rows…" can also keep all rows and only warn. Choose "Only warn: set a rule" and say what must be true: conditions such as "discharged is at least admitted", limits, allowed labels, the form of a text, or values that are not repeated. The page shows how many rows break it, and which. Under "More" you can let a rule stop: then a check fails, and a model gives no answer for such a row. A blank breaks no rule. Broken rules appear under "Found", and "Changes" lists all of them.

```python
p.rules(
    "stays",
    [
        {"formula": "discharged >= admitted", "level": "stop"},
        {"column": "age", "min": 0, "max": 120, "when": 'kind == "person"', "share": 1},
    ],
)
p.check("stays")
```

On the command line, `ithax-ml rules stays rules.json` sets them, and `ithax-ml rules stays` checks them and ends with code 3 when a rule that stops is broken. A model takes along the rules that one new row can be checked with.

```
ithax-ml clean study --similar city
```

In Python, `p.similar_spellings("study", "city", alike="loose", times=5)`. Both only propose; the pairs go into a `replace` step.

**Numbers with units.** "Clean this table" finds columns such as `52 kg` and says how many values have which unit. The fix makes a new column in the unit you choose. In the list of types on Data, "Numbers with units…" opens the same form. It knows units of weight, length, volume, time, temperature, pressure and energy. A number without a unit stays blank, unless you say what it is in: `in_unit(weight, "kg", "kg")`. Stone and gallons are not known, because "11 st 4" is two numbers and gallons differ by country.

**Values that a formula cannot read.** In your own table, `in_unit`, `amount`, `read_date`, `with_time` and `from_unix` give a blank, and the finding says how many. In new rows to predict, such a value stops the scoring and names the row, because "52 stone" is not the same as "not known". A comparison with the training rows looks at the numbers that were read, not at the text.

**Dates that can be read in two ways**, such as 05/04/2024 10:00, are never read without asking. The finding shows both days, and you press the right one. Amounts in several currencies get a column with the sign and one with the amount. They are never converted.

**Compare a new file with the one before.** With `like`, or under the name of a table there is, the notes say what is different: labels, blanks or a currency that were not there before, missing and new columns, and fixes that found nothing to change. Labels that only locked test rows hold count as new. If values do not fit the types of the table before, nothing is imported until you decide per column:

```python
p.add("february.csv", like="january", own_types=["day"], accept_blanks=["weight"])
```

`own_types` takes the type of the new file. `accept_blanks` keeps the type and makes these values blank; the report repeats how many. On the command line these are `--own-type day` and `--accept-blanks weight`, with `all` for every column. The same holds when a saved query or a combination is made again.

A column with several currencies, such as $5 and €5, stays text; choose `amount` if the signs do not matter. A model remembers the signs it learned from. If a later file, a request or a drift check has another one, such as € after $, the answer says so; nothing is converted.

"Clean this table" finds such dates and offers the step. A file with a few letters cut in half is still read: those places show as � and are counted in a note. In JSON, a field inside a field becomes a column such as `snippet.title`.

**Add several files.** "Add data…" in the browser takes any number of files, by choosing, dropping or ticking them in an approved folder. You can change each table name before you import. A file that cannot be read says why in its own line, and the others still go in. The folders say how many data files they hold. Those without any are put away until you ask for them. On the command line, name the files after each other: `ithax-ml add a.csv b.csv`. There the first file that cannot be read stops the rest.

**Summarize.** Each row shows how many records are behind the figure. Write a date column as `signup:month` to group it by month, and as `signup:weekday` or `signup:hour` to put the same weekdays or hours of all dates together. A chart draws a date from its first to its last period, with a gap where there are no rows, and hollow points where the first or last period is not complete. A date and a label together make one line per label: the largest three, with the others named below. Codes such as 999 and different spellings of one label are named above the chart.

```python
p.summarize("passengers", ["Pclass", "Sex"], value="Survived", how="mean")
```

**What is in it?** Explore opens on an overview of the table: up to eight findings, each with how sure it is and a link to the next step, then every column with its values and blanks, then the columns that go together. All other questions stand at the left. Choose a column under "What do you want to understand?" and what goes with it comes first. A finding you do not need can be set aside; it comes back when the table changes and the finding does too.

How strongly two columns go together is a number from 0 to 1 that means the same for numbers and labels. Up to 0.1 is not listed, and from 0.3 on it is called clear. Of the pairs that are listed, at most about one in twenty is chance. What goes together is not always a cause, and testing a listed pair on the same rows does not confirm it. In a project that predicts, nothing is compared with the target until test rows are set aside.

At most one question stands above the findings, such as "Do the rows with the same customer_id belong together?". Your answer changes the findings, and "Not now" puts the question away until the table changes.

Of a table with more than 20,000 rows, the first findings come from 20,000 rows picked at random and say so. The exact ones take their places when they are ready. Links come from up to 100,000 rows, and shares, averages and counts from all rows. An overview does not wait for a training that is running.

```python
p.overview("customers", understand="churned")
```

On the command line it is `ithax-ml overview customers --understand churned`, with `--all` for more than five findings.

**The overview next month.** When the rows of a table were replaced, for example by next month's file, the overview has a part "Since the last overview". It says which findings changed, are new, are gone, or are the same within chance. A link counts as changed only when its strength moved by more than chance, and one that was just too weak to be listed before is not called new. The same holds for counts of rows, such as blanks, values far from the others or a rare outcome. Several rows of one person are alike, so they count for less than as many people would. Findings that compare two months are left out, because they are about other months each time. If other test rows were set aside, findings about the target are left out. With several earlier overviews, "Compare with" chooses one. The same with `p.overview_since("customers")` or `ithax-ml overview customers --since`.

- **Only some rows.** Write a formula beside "Only rows where", such as `region == "West"`. Every finding then says which rows it is about. In Python it is `where=`, on the command line `--where`.
- **Is it the same in every group?** Some links turn round or nearly vanish once rows are compared only with others of their own group or time. Big hospitals treat the worst cases, so a good treatment can look bad. Such a link says so: "Turns round inside each region". The app cannot know which of the two figures is the right one for your question.
- **What could you predict?** A table without a target lists up to five columns that a model could learn, each with the reason.

**Where are the blanks, and why?** Columns that are blank in the same rows are one line in "Where are the blanks?". Below the picture stands what goes with them: "income is blank for 31 of 100 rows with age over 60, for 6 of 100 under 30". Filling such blanks with the average makes the older people look like the others. Values that were taken only at some visits are named too, because they are blank by plan. In Python it is `p.blanks("customers")`, on the command line `ithax-ml blanks customers`.

**This month beside last month.** Choose the older table under "Compare with". Every column is new, gone, changed or the same. "Changed" means more than chance would do with so many rows. When a column names the rows, such as `order_id`, you also get the rows that are new, gone or changed, and which columns changed in them. "Keep these rows as a table" saves one of the three lists. Locked test rows stay out.

```python
p.compare_tables("orders_may", "orders_april", by=["order_id"])
p.keep_differences("orders_may", "orders_april", "changed", "corrected_orders")
```

```
ithax-ml compare-tables orders_may orders_april --by order_id --keep changed corrected_orders
```

**One column, or two.** Every column name opens "How is a column spread?". Below the chart are its blanks, its odd values, the five columns that go with it most and how it changed over time. With a second column you read how strongly the two go together and whether that may be chance. In Python: `p.about("customers", "age", "income")`, on the command line `ithax-ml about customers age income`.

**What stands out for this number?** Choose a number, or the number of rows, and how many full months to look at. You get how it changed against the months before or the same months of last year, the group of rows that moved it most, and its largest groups. A month that is not complete is left out, because half a month always looks like a fall. With several rows per customer, an average is judged by how many customers it rests on, not by its rows.

```python
p.stands_out("sales", "amount", months=3, against="year")
```

```
ithax-ml stands-out sales amount --months 3 --against year
```

**Make a chart.** Under "Ask a question", choose "Make a chart". Choose what goes across, and if you like what goes up, a summary and a colour. The chart that fits is drawn at once, and "Kind of chart" lists the others that the same columns can be.

| Chosen | You get | Also |
| --- | --- | --- |
| A date | A line of the number of rows | Bars; area; calendar |
| A date and a number | A line of the average | Bars; averages with their range; calendar |
| A date and a label as colour | A line for each of the three largest groups | Area, with the parts on top of each other; slope, from the first to the last whole period |
| A number | A histogram. Zoom in for finer bars | Density curve; cumulative curve; box plot; single rows. With a colour, the two curves compare up to three groups |
| A label | Bars | Dots on a line from zero, for many labels; treemap; map |
| A label and a number | A box plot. With a summary: bars | Box with many steps; violins; ridgelines; single rows; averages with their range; two dots with their distance; map |
| Two numbers | Points; from 20,000 rows a density grid | Points with a straight or a smooth line; distance from the straight line; hexagons; contour lines; bubbles, with a third number as their size |
| Two labels | Bars beside each other; above 6 by 6 a heatmap with like groups side by side | Stacked; shares of 100%; treemap in two levels; answers around a middle; two dots with their distance |

A date has "By" beside it: from each day to each year, or its weekday or hour. A chart by weekday puts all Mondays together, and an hour without rows keeps its place. "Columns that move together", "Groups compared on many columns" and "Every pair of numbers" (three to five) take a list of columns instead, under Options.

**Names for codes.** A table often holds 1, 2 and 3 where people say "Phase I", "Phase II" and "Phase III". Below a chart whose labels are only numbers, press "Name them" and write a name beside each code, or paste a list. Data has the same under the name of a column, and "Names from a file" names many columns at once: from a table with the columns `column`, `code` and `name`, or from a data dictionary of REDCap. What does not fit is listed before anything is saved. From then on charts, dashboards, the overview, tests and models say the name. No number changes, and filters, formulas and SQL still use the code: `phase == 3`. Say whether the codes are steps on a scale, labels without an order, or amounts that stay numbers. The names go along when tables are joined, copied or replaced by a newer file. If two tables under each other name a code differently, the new table gets no names for that column and says why.

```
ithax-ml names trial phase 1="Phase I" 2="Phase II" 3="Phase III" --title "Study phase"
ithax-ml names trial --from codes.csv
project.names("trial", phase={2: "Phase II", 3: "Phase III"})
```

**Several measures in one column.** Laboratories often send one row per test: `value` is glucose in one row and sodium in the next. The overview notices this and asks, for example, "Is value something else for each test?". After Yes, every test has its own smallest, median and largest value, results that were entered twice with different numbers are listed by name, and the mixed column is compared with nothing. After No, the question does not come again. A model that uses the mixed column says so in its notes. The app looks for another test of the same person at the same visit or date. Without a visit or date it cannot tell a repeat from a second visit, so it lists none.

Results such as `<12` are below the limit of measurement. On Clean you can leave them as text, make them blank, or use the limit as the number. The last way makes two new columns: the number, and one that marks the rows at the limit.

```
ithax-ml measures lab value=test    # value=no for one measure
project.measures("lab", value="test")
```

A model keeps the names it was trained with. `/v1/schema` lists them, and `/v1/predict` adds a `label` beside the code only when a request asks for it with `"labels": true`, so programs that read the answers today go on as before.

**One chart for each group.** Under "A chart for each", choose a label. The same chart is then drawn for its largest values, up to 12, side by side and with the same axes, so a longer bar is a larger number everywhere. Zooming in one panel zooms all. "Its own in every panel" under Axes shows the shape of small groups better, but lengths can no longer be compared. Page up and Page down go to the same place in another panel. This works for lines, bars, histograms, box plots, averages, curves and points. All panels together draw at most 2,700 single rows, chosen at random.

If you know a chart by the name another program gives it, open "Find a kind of chart" and type it: boxenplot, px.violin and mark_rect all work. For a kind that is not drawn here it says what to use instead, and why.

Density curves, violins and ridgelines are smoothed. Under Options, less smoothing shows peaks that lie close together, and more hides accidents. They end at the lowest and the highest value, because no row lies beyond. A group with fewer than 20 rows shows its rows instead of a shape. Pointing at a curve says which share of the rows lies below that value; its height alone means nothing. Single rows come in two forms: a strip shakes them a little, a swarm sets them side by side and becomes a strip when there is no room. Both draw at most 200 rows per group, and fewer when there are many groups. A straight line has a band, the 95% range of the line and not of the points. A smooth line has none. "Distance from the line" puts the straight line at zero and shows how far each row lies above or below it. A line through these points that bends away from zero says that a straight line does not fit. Contour lines hold 50%, 80% and 95% of the rows.

Areas and treemaps show parts of a whole, so they take the number of rows or a total and refuse averages. "Answers around a middle" is for scales such as unhappy to happy, with up to seven answers. It knows the usual words and puts the middle answer on both sides of zero; with other words, name it under "Answer in the middle". A slope leaves out a first or last month that is not complete. On a calendar a day without rows is empty, which is not the same as zero. Bubbles are single rows, at most 200.

**A map.** Choose "Map" under "Kind of chart" and add a file with the borders of your countries, regions or districts: GeoJSON, up to 20 MB. The app ships none and loads nothing from the internet. Statistics offices offer such files, and the file stays in your project. The column across has the names or the codes of the places. Capitals, accents and zeros in front make no difference, and the column of the file that fits best is chosen, which you can change under "Names to match". With several files, the one that fits your places best is taken until you choose. Places that are not in the file are listed below the map, with a similar name if there is one.

A map shows an average or a share, because totals mostly show where the most rows are. You can still choose the number of rows or a total, and the chart says this. Five colours go from pale to dark, with as many places in each, or each equally wide. Where values lie below and above zero, each side has its own colour, pale near zero, and gets its share of the five. A place without a value stays empty. Where the file has several areas with one name, all get the figure of that name, and a line below the map says so. The numbers stand in a table beside the map, the first 100 of them until you choose "Show all". Every area has its true size compared with the others, so countries far north look flatter than on street maps.

"Save this chart" keeps your choices under a name, in `charts.json` in the project. No numbers are saved, so a saved chart always shows the table as it is now, after cleaning too.

```python
c = p.chart("passengers", "Pclass", "Fare")  # c["kind"] is "box", c["kinds"] lists what else fits
p.chart("trips", "start:weekday", colour="start:hour")
p.chart("passengers", "Pclass", colour="Sex", kind="share", options={"order": "name"})
p.add_borders("regions.geojson", "Regions")
p.chart("trips", "region", "price", kind="map", options={"borders": "Regions"})
p.chart("trips", "start:month", notes=[{"text": "Strike", "x": "2024-03", "x_to": "2024-05"}])
p.save_chart("Fares by class", c)
p.open_chart("Fares by class")["result"]["sentence"]
```

`options` are `order` ("size" or "name"), `groups` (at most 30), `bars` of a histogram, `shows` ("range" or "spread") of averages, `method` of a clustermap, `parts` ("share" makes each period of an area 100%), `middle` of a scale of answers, `week` ("sunday") of a calendar, and `borders`, `names_in` and `classes` ("places" or "width") of a map. A note has a `text` and `mark`, `x`, `y`, `x` with `y`, or a stretch from `x` to `x_to` or from `y` to `y_to`. `also="weight"` names the second number of bubbles and of two dots. `panels="region"` draws the chart for each region, and the option `axes="own"` gives each its own axes. On the command line: `ithax-ml chart passengers --across Pclass --up Fare --save "Fares by class"`, then `ithax-ml chart --open "Fares by class"`. `--list` and `--find boxenplot` do what they say. `ithax-ml borders --add regions.geojson` adds borders, `--kind map --borders regions` draws them, and `--note "x=2024-03: Strike"` writes a note.

**Dashboards.** Under Explore, "Dashboards" shows up to eight charts side by side. Press "Add to dashboard" under any chart, or make a dashboard first and add charts and single numbers there.

- Filters stand above the charts and act on all of them: ticks for labels, from and to for numbers and dates. A chart whose table does not have the column says "Not filtered by city". Click a bar or a box to keep its value, and the button "Show only Rome" below it sets the filter.
- "Add a number" makes a tile such as "Rows in May 2024: 1,204, 6% fewer than in Apr 2024". It takes the last complete month, week or other period.
- Drag the lower edge of a chart, or press the arrow keys on it, to make its row higher or lower. Two charts side by side share one height. A double click or Enter brings back the usual one. Heights stay in this browser.
- "More" on a chart has Edit, Up, Down, its width, Copy and Remove, "Add to report", and a test that fits it. "Full screen" shows the other tools of the chart, such as zoom, Table and Download.
- A dashboard keeps choices, never numbers, in `dashboards/` in the project. It always shows the tables as they are now, so a cleaning step changes its charts the next time it is opened. A chart that takes longer than 5 seconds is not drawn again by itself: it says what changed and has a button "Update". If a column is gone, its chart says which one.
- "Save as a page" makes one HTML file with the pictures and the numbers behind them. Filters do not work in it.

```python
p.add_to_dashboard("Fares", p.chart("passengers", "Pclass", "Fare"))
p.add_to_dashboard("Trips", p.one_number("trips", across="start:month"), width="full")
p.dashboard("Fares", [{"column": "Sex", "values": ["female"]}])
```

`ithax-ml dashboard Fares --filter Sex=female --filter Age=18..65` prints the sentences. `--add "Fares by class"` puts a saved chart on it.

Each kind can also be called by itself: `p.histogram`, `p.boxes`, `p.averages`, `p.grouped_bars`, `p.density` and `p.summarize`.

A sentence above each chart says what it shows, and the note below it which rows are left out. The width of the bars follows the rule of Freedman and Diaconis, rounded to a width that people count in. You can also set the number of bars. Three groups get a colour, and a dash, a shape or a line in the bar that says the same without colour. The others are named in the note, or make one grey part in stacked bars. Averages cannot be stacked, because they do not add up.

**Explain why a number changed.** Give two filters. The change is split into *mix* (more rows in a group that differs from the average) and *rate* (the group itself changed). The parts add up to the total.

Add `how="sum"` to explain a total: it is split into more or fewer rows and a different average. Dates in filters are plain text, such as `day >= "2024-03-01"`, or `date("2024-03-01")`. `p.last_periods("sales")` gives the filters for the last two full months, and the months, quarters and years to choose from.

```python
r = p.explain_change("passengers", "Survived", "Embarked == 'S'", "Embarked == 'C'", ["Pclass", "Sex"])
print(r["sentence"])
```

This shows where a change happened. It does not prove the cause.

**See everything at once.** A clustermap colours a table of numbers and puts alike rows and columns side by side. On the Explore page, choose it under "Kind of chart".

```python
p.clustermap("passengers")  # which numbers move together
p.clustermap("passengers", method="strength")  # labels too, from 0 to 1
p.clustermap("passengers", by="Pclass")  # how groups differ, in standard deviations
```

It describes the rows and tests nothing. Test a pair that matters with `p.relate`. On the command line: `ithax-ml clustermap passengers --by Pclass`.

**Find groups of similar rows.** Leave the number out and 2 to 10 are tried.

```python
g = p.find_groups("passengers", features=["Age", "Fare", "Pclass", "Sex"])
g["result"]["groups"]  # size of each group and what sets it apart
p.save_result(g, "passenger groups")  # every row with its group, as a new table
```

- **Groups always come out, also from noise.** Read two numbers first. *Silhouette* says how clear the groups are; compare it with the one for shuffled data and the one for a single stretched cloud without groups. *Stability* says if the same groups return when other rows are used: 1 is identical, 0 is chance. A note warns when either is poor.
- **Look at each group too.** *Comes back* says how much of one group is found again when other rows are used. Below 75% the group is doubtful; below 60% do not rely on it, and a registered version with such a group fails a check before production. A high share is no proof that a group is real.
- **Long tails are pulled in and far values limited first.** Otherwise a few very large amounts decide the groups. This can hide a small group that lies far away; a note then names it. `prep={"transform": "none", "outliers": "keep"}` compares the numbers as they are.
- `method="gaussian_mixture"` allows stretched and overlapping groups and gives each row a probability. It picks the number of groups by BIC.
- Group 1 is the largest. Numbers do not keep their meaning when you search again, so **give the groups names**: `p.name_groups(g, {2: "big spenders"}, {2: "Call them in March."})`. Answers then have a column `group_name` beside the number, in files, over HTTP, in streams and in exports. A registered version keeps the names it was registered with. When you search the same table again, a group that shares at least 75% of its rows with a named one is offered that name; `p.name_groups(g, offered=True)` takes them. On the command line: `ithax-ml name-groups 3 2="big spenders"`. In the browser, choose a group in the table.
- Columns with the role target, id, group, time or ignore are left out, and so are columns whose name ends in "id". Name `features` to choose yourself: the groups depend on it more than on the method.

**Find unusual rows.** You say how many rows you can check, because the data cannot say how many are wrong.

```python
u = p.find_unusual("passengers", handle="20/1000")  # 20 out of every 1,000
u["result"]["top"]  # the most unusual rows and the columns that make them stand out
p.explain_row(
    u, row=259
)  # one row in full, or id=... when a column has the role id; also with table="new", or "odd@1" for a registered version
```

- The standard method measures the distance from the average row and knows which columns move together, so it also finds a normal weight with an impossible height. Many extreme rows can hide each other: remove the obvious ones and look again.
- `method="isolation_forest"` makes no assumption about the shape of the data, but misses more when there are many yes/no and label columns. Rows that lie between two groups are missed by the distance, and found by the forest about one time in three.
- `method="neighbours"` (LOF) asks whether a row is odd for its surroundings, so it also finds rows between groups when the table has 20,000 rows or more. It needs 2,000. The model keeps averages of at least 10 rows and no single row. In the published card fraud table it found 398 of 492 cases in the top 1%, the distance 302.
- `method="autoencoder"` lets a small network learn what usual rows have in common, also in curves, and marks the rows that it cannot rebuild. It needs PyTorch and takes longer, see below.
- No method is best for all tables. `p.compare_unusual(1, 2)` puts two or three results side by side: the rows that all flag, and the place of each row in every one. On the command line: `ithax-ml unusual-side-by-side 1 2`; in the browser, tick them under "Results for this table".
- Unusual is not the same as wrong.
- The number becomes a fixed limit on the score, so a row gets the same answer alone or in a file. A later file can therefore have more or fewer flagged rows than planned, and scoring says so.
- `share=0.02` says the same as a share.

**Let a network rebuild each row.** An autoencoder squeezes a row through a few numbers and gives it back. What most rows follow gets through; a row that does not follow it comes back wrong.

```python
u = p.find_unusual(
    "parts", method="autoencoder", params={"middle": 8, "layers": "64, 32"}, known="broken=yes"
)
u["result"]["beside"]  # what the distance and the isolation forest flag among the same rows
u["result"]["rebuilt"]  # how well each column comes back
```

- `middle` is how many numbers a row has to pass through, at most half of its columns. `layers` are the sizes before it. `noise` hides a share of the values while it learns, 20% unless you change it, taken from another row (`noise_kind="swap"`) or left at the average (`"blank"`). `network` takes a network that you drew instead of the two sizes.
- The result always shows the distance and the isolation forest beside it, and a note tells you to prefer one of them when it finds as many of your known cases. That happens: in the published card fraud table the network found 247 of 492 cases in the top 1%, the forest 285 and the distance 302. On made-up parts whose measures hang together in curves, it found more than both.
- Each column counts by how well it usually comes back, so a small slip in a column that hangs closely on others weighs more than a large one in a column that hangs on none.
- With the last rows of a log side by side (see "The last rows side by side"), it reads them in order with a memory, and so finds histories that run another way, such as a machine before it fails. For other numbered columns, say so with `over_time="yes"`.
- On the command line: `ithax-ml unusual parts --method autoencoder --param middle=4 --param noise=0.1`.

**Check the result with known cases.** `p.find_unusual("payments", handle="20/1000", known="fraud=1")` leaves the column `fraud` out, ranks the rows, and only then counts how many known cases were flagged: "14 of your 20 known cases are among the 570 flagged rows (70%, between 48% and 85%)".

- Known cases never change a score, a flag or a reason. Columns made from the known column are left out too, and test rows that were set aside are not used.
- Add `rest_checked=True` only if somebody checked all other rows. Then you also see how many flagged rows are right, and the PR AUC.
- Below 10 known cases you get counts only. From 50 on, a model with a target usually finds more.
- A note names inputs that almost give the known cases away, such as a column that is filled in only afterwards.
- On the command line: `ithax-ml unusual payments --handle 20/1000 --known fraud=1`.
- A saved group or score that was worked out from the column you want to predict is never used as an input: it would give the answer away.

**From flagged rows to a model with a target.** Let somebody check the flagged rows, and learn from the verdicts.

```python
made = p.make_list(
    u, kind="xlsx"
)  # an Excel file with all flagged rows, at most 500, and one random row for every five of them
# Write yes or no in the column "verdict", in Excel for example, and save the file.
back = p.read_list(made["list"], "checked.xlsx")
# "38 of 200 flagged rows were real, and 0 of 40 random ones. Up to 9% of the other rows may still be real."
back["words"]
back["table"]  # a new table with the verdict as target
```

- **The random rows show what the search missed.** They come from all rows that are not on the list for their score. The order is mixed and the file does not say which rows were flagged, so nobody is swayed. A known answer in the table, such as the target, is left out of the file.
- Leave the verdict blank when nobody knows. Such rows are left out and never count as no; the checked rows then stand for them.
- **An Excel file or a CSV file.** In the Excel file each cell of the verdict offers yes and no, ids stay as they are, and sorting by a heading keeps the rows together. Its last sheet says how to fill it in. Without `kind` you get a CSV file, for any program.
- With a column of the role id, verdicts find their rows by it. An id that repeats is refused, and so is one that is not on the list: Excel drops zeros in front of a number and digits after the 15th when it opens a CSV file. The other columns are compared too, so a list is refused when one column was sorted or moved without the others. Without such a column the list has row numbers and a checksum of the table.
- The new table has a weight, `stands_for`: 1 for a flagged row, and for a random one the number of rows it stands for. **Scores count by it, learning does not**, because one random row can stand for a thousand others. `p.train("lightgbm", learn_weight=True)`, or `--with-weight`, learns with it too. Both are scored the same way, so compare them.
- `p.lists()` shows the lists with what was found on each, also who checked them if you say so with `judge="..."`.
- On the command line: `ithax-ml make-list 3 --kind xlsx`, `ithax-ml read-list 1 checked.xlsx`, `ithax-ml lists`. In the browser: "Make a list to check…" beside the flagged rows.

**Ask in SQL.** Every table of the project can be queried by its name, with [DuckDB's SQL](https://duckdb.org/docs/stable/sql/introduction). Put names with spaces in double quotes.

```python
p.query("SELECT Sex, avg(Fare) AS fare FROM passengers GROUP BY Sex")  # a polars table
p.save_query("SELECT * FROM passengers WHERE Age < 18", "children")  # a new table in the project
```

In the browser, open Data and then "Query with SQL". You do not have to know SQL:

- **Choose** on the left: the tables, what to show, which rows, and their order. The page writes the query and shows its rows as you go. A second table is linked by the columns that fit best, and the page says how many rows find a match.
- **Type** on the right. The choices follow what you type. If they cannot show it, such as a query inside a query, they say so and leave your text alone. Ctrl+Enter runs it, Ctrl+Space suggests names.
- **Tables and columns** lists all names. A click puts a name where it belongs, with its comma, and links its table if needed.
- **Examples…** has questions about your own table to start from. **Save query…** keeps a query under a name, and "Saved and recent…" also has the last 20 you ran.
- A short result with a name and a number per line is drawn as a chart too. "Keep all rows as a table" makes a table to chart, test and train on.

- A query sees the types you chose and the table steps. After a split it does not see the test rows.
- It can only read tables of the project. It cannot open files or change anything.
- A saved table remembers its query. When a table it was made from changes, the workbench says so. Save the query again under the same name to update it: types, uses and steps stay.

**Clean up with table steps.** Steps run before anything else and are saved in the project.

```python
p.steps(
    "passengers",
    [
        {"op": "filter", "formula": "Fare > 0"},
        {"op": "derive", "name": "family", "formula": "SibSp + Parch + 1"},
        {"op": "replace", "column": "Embarked", "values": {"S": "Southampton", "C": "Cherbourg"}},
        {"op": "dedupe", "columns": ["PassengerId"]},
    ],
)
```

| Step | What it does |
| --- | --- |
| `filter`, `derive` | keeps rows, or makes a column, by a formula. A result such as 1 / 0 is a blank. |
| `replace`, `tidy` | swaps values in a `column` or in several `columns`; removes extra spaces and, with `case`, makes letters `lower`, `upper` or `title` |
| `fill` | puts a fixed `value` where `columns` are blank, or with `how` a value from other rows, see below |
| `blank` | turns `values`, or everything `below` or `above` a limit, into blanks |
| `drop_missing`, `dedupe` | removes rows with a blank in `columns`; removes repeated rows |
| `rename` | gives columns new names: `{"op": "rename", "names": {"Income": "income"}}` |

Write a column name with spaces as `[Total due]`.

**Find what needs cleaning.** `p.suggest_cleaning("passengers")`, or `ithax-ml clean passengers`, looks for repeated rows, a total in the last row, blanks, stand-ins for "unknown" such as 999, different spellings of the same value and numbers kept as text. Codes such as -9 are found in numbered columns with answers on a short scale, and are one finding for all of them. Each finding brings a ready step, except a question such as "Is Male the same as M?". `limits` in the answer says what the search can miss. `p.preview_step("passengers", step)` shows what a step would change. Nothing is saved by either.

**Without a formula.** In the browser, open the Data page and press "Clean this table". On the right you see every column with its quality: a small picture of its values, its range, the share of blanks, how many different values it has, and what was found in it. Tick the columns to fix there. On the left you choose the fix: fill or remove blanks, keep or remove rows, replace values, calculate with two columns or across many, take a part of a date, put numbers into groups. You see the rows and values that change before you save, and you can undo each fix. The file itself never changes.

"Found" lists what stands out in the whole table, "Blanks" shows where values are missing, and "Changes" has everything that was saved.

**Rename columns.** On "Clean this table", open a column and press "Rename…". Before you save, the page says what follows by itself, such as the use of the column, its type, its rules, later fixes, saved charts and dashboards, and what you have to change: saved queries and your own Python code keep the old name. "Tidy all names at once" makes `Total due (%)` into `total_due_pct`, for all columns. No value changes, and undoing the fix brings the old names back. The next file may have the old names or the new ones. A model keeps the names it learned, and still reads the table. On the command line:

```
ithax-ml clean passengers --rename Fare=fare --dry-run
ithax-ml clean passengers --tidy-names
```

In Python: `p.rename("passengers", {"Fare": "fare"})`. With `save=False` it only says what the new name would touch.

**A code for "not known", such as 99.** Choose "Turn wrong values into blanks…" and type the value. The page says which columns hold it, and where it stands far from all other values. There it is probably a code. Where it lies among the others, such as an age of 99, it can be real. In Python: `p.find_values("passengers", [99])`.

**Fill blanks from other rows.** `fill` with `how` takes the last known value (`forward`), the next one (`backward`), or a straight line between the two (`between`). `within` keeps the rows of different patients, shops or players apart, and `order` says which row comes first:

```python
p.steps(
    "visits", [{"op": "fill", "columns": ["weight"], "how": "forward", "within": ["patient"], "order": "day"}]
)
```

- Several columns can be filled in one step. `within` and `order` take several as well: `"within": ["site", "patient"]` when patients are numbered from 1 in every site, and `"order": ["year", "visit"]` when the visits start again each year. The lowest number or the earliest date comes first, the next column decides between rows that are the same in the one before, and rows that are the same in all keep the order of the table. With several columns in `order`, `between` counts every row as one step.
- `same` is for facts that never change, such as a patient's sex or the material of a product: `{"op": "fill", "columns": ["sex"], "how": "same", "within": ["patient"]}`. It takes the one known value from any row of the same patient. Where these rows disagree the blank stays, and the page says how many there are.
- Do this in the table that has a row per visit, before you combine it with others. In a table with one row per patient, the row before is somebody else.
- If the value is in another table, such as laboratory results for a log, see [Match by time](#match-by-time).
- A row without a patient or a day has no place among the others, so its blank stays. So does a blank before the first known value.
- A model repeats the fill when it predicts, from the rows that come with it. A single new row has no neighbours, so the preparation fills its blank.
- A forecast only offers `forward`, because it cannot know later rows.
- `mean`, `median` and `common` (the most common value) put a statistic into the table, for all rows or `within` each group. Only a project that explores and trains no models has them. Everywhere else they belong to the preparation, because an average of all rows also knows the test rows.
- When such a project goes on to predict, its filled tables stay as they are. Setting test rows aside undoes these fills in the table that you predict from, and the preparation fills the same columns with the same kind of value from training rows: `p.split("visits", move_fills=True)`, or `--move-fills` on the command line. In a table that was saved or combined after the fill it cannot be undone. The app then says so and leads to the table before it.

**One number from many columns.** "Calculate across several columns…" gives the total, the average, the smallest, the largest or how many are filled in, for each row. In a formula: `total(pain_1, pain_2, pain_3)`, `average(...)`, `min(...)`, `max(...)` and `filled(...)`. Blanks do not count. A row with blanks only gets a blank, not 0. `min` and `max` need several values: for the smallest value of a whole person or shop, use Combine tables. `whole(x)` rounds to a whole number, so that `text(whole(month))` gives 4 and not 4.0, and `true` and `false` can be written in small letters. A column with such a name needs brackets: `[true]`.

**Where it is saved.** A fix is saved in the table at once, as a line in `project.toml`. The rows as imported stay in the `data` folder of the project. The step Clean, above the table, shows it before and after, "See it as imported" shows the first rows, and "Where?" names the folders. To keep a cleaned version apart, press "Save as a new table or file…":

```python
p.save_copy("passengers", "passengers cleaned")  # restore=True also undoes the steps on the first table
p.save_file("passengers", "cleaned.xlsx")  # into the exports folder; .csv, .parquet and .duckdb work too
```

On the command line: `ithax-ml save passengers --as "passengers cleaned"` or `--file cleaned.xlsx`. To predict new files, train on the first table: its models repeat the steps on every new file, and models of a copy do not.

**Excel files.** They hold the values as they are: text stays text, also `007` and `=1+1`, dates are dates, and blanks stay blank. The last sheet, "About", says which file and fixes the table comes from. Excel holds 1,048,575 rows and 15 digits per number: a longer table is refused, and columns with longer numbers are written as text, with a note. The numbers behind a chart, a test between groups and the list of runs can be saved as Excel files too.

**Blanks.** The part "Blanks" of the same page draws which rows are blank in which columns, and sorts the columns into mostly, partly and hardly blank. Columns that are blank in the same rows are one line, and so are numbered columns such as `visit_1` to `visit_40`. "What to do…" offers, per line, to leave the blanks, to choose how models fill them, to add one yes/no column that marks them, not to use the columns, to remove the rows, or as a last resort to type a value. It says how many rows would go before you choose.

**Fill blanks by statistics.** `p.suggest_fills("passengers")`, or `ithax-ml fills passengers`, says for each column how a model should fill it, and why. It hides one known value in five, guesses it with the average, the middle value and an estimate from the other columns, and compares the errors. The estimate is taken when it misses by at least 10% less than the average. Otherwise a long tail gets the middle value and an even spread the average. Columns with two values get the most common one, and labels keep "missing" as an answer of their own. A column that is mostly blank is not estimated. Ids and the target are never filled.

The table keeps its blanks. `p.prep("passengers", {"numeric_missing": "auto"})` applies the suggestions to new models: each run learns the values again from its own training rows. Tree models get the blanks as they are. In the browser: "Clean this table", "Fill blanks by statistics…", which also draws the values before and after. The `fill` step with a typed `value` is for blanks whose meaning you know.

**Choosing among many columns.** Wherever you choose several columns, there is a search, numbered columns can be ticked as a whole, and what you chose stays in view above the list.

Where models learn, filling with an average, scaling (standardizing) and encoding are not steps, because they learn from many rows. They are under "4 Prepare for models" on the same page, and learn from the training rows only.

**How tables are stored.** A project keeps the rows of its tables and splits as DuckDB or as Parquet files. New projects use DuckDB files, and projects from before keep their Parquet files until you change that. Every number, model and query is the same in both. Programs that use DuckDB 1.4 or newer can open the DuckDB files, and most data tools can open Parquet. Reading and training take about as long in both. Writing a large table takes longer as a DuckDB file: with 5 million rows and 50 columns, an import took 3 seconds in both, the first query after it 8 seconds instead of 4, and a split 17 instead of 8. Which one takes less room depends on the data. The choice is under "Project settings and log", "Stored tables", and there you can also save all tables as files.

Imported files stay as they were given, also Parquet files in a project with DuckDB files. The app never writes to them. What it reads, splits and makes from them is stored in the form of the project. Before it works out the rows of an imported Parquet file again, it compares the checksum with the one from the import. If somebody changed the file, the app says so, and importing the same file again repairs it. The size of a table, under "Where?" on the Data page, and "Free up disk space" count the imported file and what was made from it.

```python
p.storage("duckdb", convert=True)  # or "parquet"; without convert, only for what is stored from now on
p.save_tables("parquet")  # one file for each table, in a new folder of the exports; "csv" and "duckdb" too
```

On the command line: `ithax-ml storage duckdb --convert` and `ithax-ml save-all --kind parquet`. Converting leaves imported files out. It goes one file at a time and checks every value before the old file goes. It needs free space for a second copy of the largest file. You can stop it at any time and go on later. It names every file that could not be converted, and then ends with code 1. A table that a DuckDB file cannot hold exactly, such as one with whole numbers of 128 bits, stays a Parquet file. A project that has used DuckDB files can never again be opened by versions of the app from before this choice, also after going back to Parquet.

A project folder can come from somebody else. A DuckDB file in it that holds anything but the rows that the app wrote, such as a view, is refused, because a view could read other files of yours. So is one with a file beside it whose name ends in `.wal`: another program left changes there. A DuckDB file of another program can be added once that program is closed.

**Free up disk space.** A project keeps its own copy of every file you add. It also keeps a typed copy for each change of types or steps, and the rows of each split. To remove a table, point at it in the menu and press the bin beside its name, or use "Details…" on the Data page. You see what used it before you confirm. Removing a table keeps its files, because runs may need them. *Disk space* in the menu lists what no table uses any more.

```python
p.disk_space()["items"]  # size, and what would be lost
p.free_space(["copies"])  # by id
```

- *Safe to delete* are copies that can be made again. *Think before you delete* are imports, and rows that runs still need. Your own original file is never touched.
- A run whose rows are deleted keeps its scores and can still predict. Registered models keep working.
- To bring the rows back, import the same file and set the same test rows aside.
- On the command line: `ithax-ml space`, then `ithax-ml space --safe` or `--delete ID`.

## Statistician

Each result holds the question, the method, the estimate with a 95% interval, an effect size, the exact p-value, the row counts, the checks, one plain sentence and code to repeat it with SciPy or statsmodels.

| Question | Call | Method |
| --- | --- | --- |
| Do two groups differ? | `p.compare_groups("passengers", "Fare", "Survived")` | Welch's t-test |
| Do more than two groups differ? | `p.compare_groups("passengers", "Fare", "Pclass")` | Welch's ANOVA, Games-Howell pairs |
| Do several groups differ from one control? | add `control="placebo"`, or the group that counts for you | Dunnett's comparisons, with the own spread of each group |
| Do groups differ, given the value from before? | `p.compare_groups("trial", "pressure", "arm", baseline="pressure_before")` | analysis of covariance with HC3 errors; Tukey pairs for three or more groups |
| Same people measured twice? | add `pair="person"`, or `pair=["site", "person"]` when both together name somebody | paired t-test, or Wilcoxon with `method="rank"` |
| Same people at three or more times, or under three or more conditions? | `p.compare_groups("visits", "pain", "week", pair="patient", method="rank")` | Friedman's test with Kendall's W, and pairs by Wilcoxon (Bonferroni) |
| Skewed values, or a few very large ones? | add `method="rank"`, for 2 to 20 groups | Brunner-Munzel for two groups; Kruskal-Wallis and Brunner-Munzel pairs (Bonferroni) for more |
| Fewer than 10 rows in a group? | add `permutation=True`, for averages or with `method="rank"` | the same, with the groups shuffled up to 9,999 times, or in every order if there are fewer |
| Is the difference small enough to ignore? | add `equal_within=5`, or two limits such as `[-2, 5]` | two one-sided t-tests (TOST) with a 90% range |
| How sure is it that one average is larger? | add `chances=True` | Bayes' rule with weak assumptions: a chance and a range, no p-value |
| Which of two versions is better? | `p.compare_ab("visits", "version", "bought", planned=3841)` | A/B test: first how the visitors were shared out and whether it is too early, then chi-squared or Welch's t-test |
| How many rows do I need? | `p.plan_rows("share", base=0.10, smallest=0.02)` | power of a t-test, of two shares, or of a log-rank test |
| Do two arms differ over several visits? | `p.compare_visits("trial", "pressure", "patient", "arm", "week", baseline="before")` | mixed model for repeated measures: own spread per visit, own correlation per pair of visits, REML, Satterthwaite |
| How large is a share? | `p.compare_shares("passengers", "Survived")` | Wilson's range. Add `expected=0.4` for the exact binomial test against 40% |
| Did the same people change their answer? | `p.compare_shares("visits", "pain_free", person="patient", moment="week")` | McNemar for two moments, exact when fewer than 25 people changed; Cochran's Q for three to ten, with McNemar pairs (Bonferroni) |
| Do two labels go together? Do different people differ in a share? | `p.relate("passengers", "Sex", "Survived")` | chi-squared. Add `exact=True` for Fisher's exact test, which also holds with few rows |
| Do two numbers move together? | `p.relate("passengers", "Age", "Fare", method="spearman")` | Pearson, Spearman or Kendall (tau-b), always with the picture of the points |
| The same, with others held equal? | add `factors=["Pclass", "Sex"]`, up to 10 columns | partial correlation: what these columns leave unexplained of both numbers |
| Effect of one factor, others held equal? | `p.regression("passengers", "Survived", ["Age", "Sex", "Pclass"])` | linear with HC3 errors, or logistic. A label is compared with placebo, control, none or no if it has one of these, else with its most common value. Choose another with `references={"Sex": "male"}` |
| Average of each group, others held equal? | add `averages="Pclass"` to `regression` | adjusted averages, or chances for a yes-or-no outcome, with Tukey pairs |
| Does the effect of one factor depend on another? | add `products=[["Sex", "Pclass"]]` to `regression` | a product of the two factors, up to 5 |
| How long until something happens? | `p.survival_curves("patients", "days", "died", group="arm")` | Kaplan-Meier curves, log-rank test, hazard ratio for two groups |
| The same as a table for a paper | `p.survival_table("patients", "days", "died", "arm")` | one row per group, with hazard ratios from Cox models |
| What makes it happen sooner, others held equal? | `p.survival_factors("patients", "days", "died", ["age", "arm"])` | Cox regression with Efron's ties. Add `within="hospital"` to compare only inside each hospital |
| Rows come in clusters? | add `cluster="ward"`, or several columns, to `regression` | cluster-robust errors. With `alike=True` the rows of a cluster also resemble each other in the calculation (GEE, exchangeable) |
| The outcome is a count, such as falls or orders? | `p.regression("stays", "falls", ["arm"], model="poisson", exposure="days")` | Poisson with HC3 errors, or `model="negative_binomial"` for a wide spread |
| The outcome is a step, such as mild to severe? | `p.regression("stays", "severity", ["arm"], model="ordered", order=["mild", "moderate", "severe"])` | proportional odds, with Brant's test whether one effect fits all steps |
| A few rows lie far from the rest? | add `model="huber"` to `regression` | Huber's regression beside the usual one |
| Does it rise or fall from step to step, such as with the dose? | `p.compare_steps("stays", "healed", "dose")` | Cochran-Armitage for a share, Jonckheere-Terpstra for a number |
| Is a link the same inside each site? | `p.relate("stays", "arm", "healed", within="site")` | Mantel-Haenszel odds ratio, with Breslow and Day's test whether the sites differ |
| Do raters or instruments agree? | `p.check_agreement("scans", ["reader_one", "reader_two"])` | Cohen's kappa, Fleiss' kappa for three or more, Bland-Altman limits for two columns of numbers |
| What does a survey say about everybody? | `p.survey_estimates("answers", "smokes", weight="w", layers="region", units="village")` | weighted averages, shares and regressions with linearised errors |
| Factors have blanks? | add `fill_blanks=True` to `regression` | 20 filled tables (chained equations), joined by Rubin's rules |
| Does it rise or fall over time? | `p.time_trend("sales", "sold", "day")` | Mann-Kendall with Sen's slope, repaired for neighbours that are alike |

**Shares.** On Explore, "Is a share different?" asks what to compare with: nothing, a share you expected, other people, or the same people at another time. For the same people the table needs one row for each person and moment. Whoever missed a moment is left out and counted.

- If somebody answered twice, use the way for the same people. Comparing them as if they were different people gives a wrong p-value.
- The range always fits the p-value: it leaves out "no difference" exactly when p is below 0.05. With an exact test and few rows the range is made a little wider for that, or in rare cases a little narrower.
- McNemar's exact test is careful: with fewer than about 50 people who changed, it gives a false alarm less often than 5% of the time.
- These sizes of an effect come with a 95% range: Hedges' g, Cohen's dz for pairs, omega squared, Cramér's V and the odds ratio. When a combination has no rows, half a row is added to each of the four for the odds ratio, and the result says so. The ranges of omega squared and Cohen's dz are too narrow for strongly skewed values.
- With others held equal there is only the straight line (Pearson). Ranks keep a part of what the others explain and then find links that are not there. If a few very large values trouble you, make columns with the logarithms first.
- A partial correlation shows no direct cause. Columns that you did not hold equal can still be behind it.

On the command line: `ithax-ml test shares visits pain_free --person patient --moment week`, `ithax-ml test shares visits pain_free --expected 0.4`, `ithax-ml test columns passengers Age Fare --equal Pclass,Sex` and `ithax-ml test columns passengers Sex Survived --exact`.

**One control group.** When only the comparisons with one group matter, name it. There are fewer comparisons than between all pairs, so smaller differences show. The app never guesses which group it is. The p-values and ranges allow for the number of comparisons.

**A value from before.** If everybody was measured before the start, too, name that column under "Was there a value before?". The answer then compares people who started alike, which is more exact than comparing the change. It warns you when the link between before and after is not the same in every group, because one difference then does not fit all. To compare the change alone, make a column with it on the Data page.

- Use a value from before the groups began to differ. One that was measured later may already hold a part of the effect.
- With fewer than about 20 people per group the ranges are rough.

**Small enough to ignore.** "Not different" does not mean "equal": with few rows every difference stays unseen. To show that two averages are close enough, choose "Is it small enough to ignore?" and give the largest difference that does not matter to you, in the unit of the column. The app asks for it and never chooses it. The answer is yes only when the whole 90% range lies between your limits. A range of 90% is right here, because each of the two limits is tested at 5%.

**How sure is it?** "How sure is it that one is larger?" answers with a chance and with how much larger, for two averages or for the two shares of an A/B test. It assumes that nothing was known before, and says so. It gives no p-value, so that nobody picks the nicer of the two.

**Plan the rows first.** "How many rows do I need?" works for an average, a share, or the time until something happens. It needs the smallest difference that matters to you, not the one that you found. Finding that difference in 80% of such studies is usual.

- For an average it also needs how much the number varies. If your table has such a column, the app fills it in.
- For the time until something happens it needs to how many it happens while they are watched. The answer also says how many times it must happen.
- If the rows are fixed, turn the question round: "What can my rows show?"

**Which of two versions is better?** An A/B test needs one row for each visitor. The answer comes in this order:

1. Did each version get its part of the visitors? If the numbers are too far from the plan (p below 0.001), something sorts the visitors. Find out what before you look at the difference.
2. Is the planned number reached? Before that there is a range, but no p-value and no verdict, because looking until a difference shows finds one by chance.
3. How large is the difference, with its range, in points for a share or in the unit of the number.

The planned number is per version. Give `control_share=0.8` if the old version should get 80% of the visitors.

On the command line: `ithax-ml test ab visits version bought --control old --planned 3841`, `ithax-ml test plan share --base 0.1 --smallest 0.02`, `ithax-ml test groups visits spent version --equal-within 5` and `ithax-ml test groups visits spent version --chances`.

**Averages with the others held equal.** In a regression, "Averages for each" shows what each group would average if the groups were alike in all other factors.

- Each label of the other factors counts the same. Choose "As often as in the rows" (`weights="data"`) to describe the people that you have.
- In a product with another factor, the averages stand once for each label of that factor, because one average over all would hide what the product is for.
- A combination without any row gets no number, and the answer says so.

On the command line: `ithax-ml test groups plants weight group --control ctrl`, `ithax-ml test groups trial pressure arm --baseline pressure_before` and `ithax-ml test regression passengers Fare Sex Pclass --product Sex,Pclass --averages Sex`.

**What the outcome is.** The regression on Explore asks what the outcome is. Leave "An amount, or yes or no" unless one of these fits:

- **A count**, such as falls, orders or visits. The answer says how many times as many each factor goes with. If the rows were watched for different times, or stand for different numbers of people, name that column under "Counted out of". Every value there must be above 0.
- **A count with a wide spread.** When the counts vary far more than their average, a check says so and proposes this kind. The ranges of the plain kind allow for a wide spread, too, so both are fair.
- **Steps in an order**, 3 to 10 of them. An odds ratio above 1 goes with a higher step. It takes one effect for all steps. If that does not fit, a check says so, and a table shows the effect at each step.
- **An amount, and far rows count less.** Both regressions stand side by side. A list shows the 10 rows that count least, so that you can look for wrong values. It stays on this page: assistants and reports do not get it.

If rows belong to groups, such as pupils in classes, choose the column under "Rows that are alike". With "resemble each other in the calculation, too" there must be 20 groups or more, and below 50 the ranges are corrected for few groups.

**From step to step.** "Does it rise or fall from step to step?" uses the order of the steps, so it finds a steady trend with fewer rows than a comparison of all groups. Numbers have their own order. For words the app asks for it, because from A to Z is no order of mild, moderate and severe.

- For a share the steps are as far apart as their numbers: from 20 to 40 is twice as far as from 0 to 10. Words count as equally far apart.
- A check says when the steps differ in another way than a steady rise or fall.

On the command line: `ithax-ml test regression stays falls arm --model poisson --exposure days`, `ithax-ml test regression stays severity arm --model ordered --order mild,moderate,severe` and `ithax-ml test steps stays healed dose`.

**Inside layers.** Two columns with two labels each can be compared inside every site, age group or other layer: choose it under "Options", "Inside each". Rows are then only compared with rows of the same layer, so a difference between the sites is not taken for one between the groups. A check says when the layers differ too much for one number, and the table shows each of them.

**Raters and instruments.** "Do raters or instruments agree?" takes one column for each rater or instrument, and one row for each thing that was rated or measured.

- **Labels** give kappa: how much of the agreement that chance leaves open the raters reach. 0 is no better than chance and 1 is always the same. For grades of two raters, "Labels further apart count more" treats mild and severe as further apart than mild and moderate. The app then asks for the order. There is no range when every row says the same about the agreement, for example because one rater always chose the same label.
- **Two columns of numbers** give the average difference and the limits between which 95% of single differences lie. Whether those limits are close enough depends on what you use the values for, so decide that before you look. A high correlation is not agreement: two scales that always differ by 5 kg correlate perfectly.

**Surveys.** A sample seldom has everybody in the right proportion. "What does a survey say about everybody?" uses the column that says how many people or things each row stands for. If a column has the use "weight" on the Data page, it is proposed.

- Name the **layers** (strata) and the **first units drawn** (such as villages or schools) if the sample was drawn that way. Without the units the ranges are usually too narrow.
- A layer with a single unit shows no spread, so the app stops. You can join such layers, if they were drawn in a similar way.
- With a filter, the other rows still count for the ranges. So use the filter here, and don't remove the rows in the table first.

**Blanks in a regression.** Rows with a blank are normally left out. "Fill blanks in the factors 20 times" draws each blank from what the other columns and the outcome say, 20 times over, and the ranges grow by how much the fills differ. A check says how much that is. The fills are used for this answer only. The table stays as it is, and models never see them. A column that is more than half blank is refused.

**Over time.** "Is there a trend or a season?" describes a series. "Does it rise or fall over time?" tests it. Periods are often much like the ones before them, which makes chance look like a trend, so the test allows for that. From two full rounds on the season is taken out first. With fewer than 30 periods that resemble each other, about one series in ten without a trend still seems to have one. The app says so, and also when periods resemble the ones two before.

On the command line: `ithax-ml test columns stays arm healed --within site`, `ithax-ml test agreement scans reader_one reader_two`, `ithax-ml test survey answers smokes --weight w --layers region --units village`, `ithax-ml test regression stays days age arm --fill-blanks` and `ithax-ml test trend sales sold day`.

**The first table of a study.** On Explore, "How do the groups compare at a glance?" puts one row per column beside one figure per group: median and quartiles, mean and SD, or both, and for labels the number and share of the rows.

```python
p.describe_groups("patients", ["age", "sex", "pressure"], "arm")
p.describe_groups("patients", group="arm", one_row="visit", visit_column="week", visit="8", figures="mean")
```

- For two groups it adds the standardized difference: how many standard deviations lie between them. Unlike a p-value it does not grow with the number of rows.
- P-values are off. With `p_values=True` each column is tested as above, by rank for medians and with Welch's test for means, and each test goes into the log under one name.
- If a column with the use Group shows that people have several rows, each person counts once. Say which row stands for them: `"first"`, `"last"`, `"visit"`, or `"all"` to count every row. Until then the first one is shown, without p-values.
- Numbers under 5 are pointed out, because so few rows can identify a person.

On the command line: `ithax-ml describe patients age sex --by arm`, with `--one-row last` or `--visit week=8`.

**The same people at several visits.** "Do two groups differ over several visits?" needs one row per patient and visit, two arms and 2 to 10 visits. If your table has one column per visit, turn those columns into rows first. Patients who miss a visit stay in: their other visits count. That is fair only if the values you have explain why a visit is missing.

- Choose the visit that counts before you look; the last one is used if you do not. Its p-value goes into the log. The ranges of the other visits are not adjusted.
- "Method, checks and code" gives the same model for the R package mmrm.
- With other factors, such as sex, the average of each arm holds them at their average in your table, so it describes the patients that you have. R's emmeans weighs each label the same unless you ask for `weights = "proportional"`, so its averages can differ. The differences between the arms do not.
- The model needs 10 patients per arm. If it does not settle on an answer, the app says so and never changes to a simpler model by itself.

On the command line: `ithax-ml test visits trial pressure --patient patient --arm arm --visit week --baseline before`.

- **The method never changes silently.** A failed check is reported. You choose what to do. With few rows, for example, chi-squared stays and the result tells you to choose the exact test.
- **Say what size matters first.** With `smallest_effect=5` the result says if the difference is large enough, too small to matter, or undecided.
- **A label needs rows to be compared with.** A regression leaves out a label, or a combination of a product, that has a single row, and with `cluster` one whose rows all lie in one cluster. The answer names it. Join it with another label, or collect more rows. With 2 to 4 rows it gets a number and a warning.
- **Repeated ids are refused**, because the rows are not independent. When a column such as `video_id` has several rows per value, the checks say so, because the p-value can then be far too small. Test a table with one row per value, or use `cluster` in a regression.
- **A group in which nobody, or everybody, has the outcome** has no odds ratio. The regression then stops, names the group and its number of rows, and asks you to join it with another label or to leave its rows out.
- **Ranks answer in chances.** "A value from trt2 is larger than one from trt1 84% of the time." The range and the p-value come from the same calculation, so they cannot disagree. For the same people measured twice you get the typical difference and its range.
- **Several rows of one person.** Give the column that names the person the use Group, under "Used as" on the Data page. The comparison by rank then shows no p-value until you say which row stands for each person: `one_row="first"`, `"last"` or `"average"`.
- **Every test is logged** with all its settings, the statistic, the size of the effect, the versions and a fingerprint of the table. `p.test_log()` and the list of tests under the answer on Explore show them with p-values that allow for how many tests there were (Holm).
- **Tests that belong together.** Give them the same name under "Belongs to question", or `family="fares"` in Python. Their p-values are then adjusted among themselves. Once you have done all tests of a question, close its list. A closed list takes no more tests, and only then you can choose the false discovery rate instead: it finds more, and about one in twenty of its findings is chance. Holm keeps the chance of even one false finding at 5% or less. The log shows when a list was closed, opened again and adjusted in another way. "Do again" also works after a column got a new name.
- **Do it again.** "Do again" beside a test opens its form with the same settings. The answer says whether the numbers are the same, and whether the table has changed since. On changed data it counts as a new test.

```
ithax-ml test groups passengers Fare Pclass --rank --question fares
ithax-ml test columns passengers Age Fare --method spearman
ithax-ml test regression passengers Survived Age Sex Pclass
ithax-ml test log fares
ithax-ml test again 3
ithax-ml test question fares --close --adjust fdr
```

## Data scientist

```python
import lowcodeml as lc

p = lc.create("model", task="classification")
p.add("titanic.csv", "passengers")
p.types("passengers", Pclass="category")
p.roles("passengers", Survived="target", PassengerId="id")
p.split("passengers")

a = p.train("logistic")
b = p.tune("lightgbm", {"max_depth": [2, 4]}, params={"n_estimators": 60})
p.compare(a, b)
```

**Name runs and write down what you think of them.** A name takes the place of the label. The run itself never changes, and the log says only that a note changed, not its words.

```python
p.note(a, "Without the postcode. Ask Ann first.", name="No postcode", tags=["idea"], favourite=True)
p.runs("ann", tag="idea")  # runs with these words in their name, tags or note
```

On the command line: `ithax-ml note 1 "Ask Ann first." --tag idea --star`, `ithax-ml runs --tag idea` and `ithax-ml note 1 --hide`. In the browser, "Note…" on a run has the same, each line of the list has a star, and from eight runs on there is a search field. The note goes into the model card when you register the run.

**Choose the split that matches real use.** Give a column the role `group` (patient, well, customer) and its rows stay together. Give a column the role `time` and validation rows always come after the training rows. The split then follows the role unless you name another strategy.

When rows stay together by a group and the target is an outcome, each part also gets its share of every outcome, as near as whole groups allow. An outcome that only one or two groups have is kept for learning. A large group is as likely to be a test group as a small one. Only a very large group is always kept for learning: one that alone holds more than one and a quarter times the rows asked for as test rows, such as a school with 15% of all rows when 10% are set aside. The test score then says nothing about that group. Splits made with a version from before the end of December 2026 took the largest groups too often: set test rows aside anew, and train again, for scores that hold for groups of every size. Repeating an older analysis keeps its way of dividing and says so. After the split, the Data page says how often the rarest outcome is in the test rows and in each fold. A part without an outcome is named, with the advice to use fewer folds, and rows to learn from that hold only one outcome are refused.

**Rows that belong together.** If one customer is in the rows to learn from and in the test rows, a model is tested on what it has already seen, and scores look too good. "Choose what to predict" asks, one question at a time:

- "Keep the rows of each customer_id together?" It is asked when at least 5% of the rows share their value with another row and the column has at least 20 different values. The name must say what a row is about, or two other columns must hardly change within one value.
- "Will the model be used on later rows?" It is asked when there is a date, or a number that rises with the rows.

Yes gives the column the use Group or Time. No is remembered, also for next month's file. Nothing is regrouped without an answer, and an unanswered question fails one check before a model goes live. Copies of rows are counted, with a link to the fix.

```python
p.related_rows("visits")["questions"]
p.roles("visits", customer_id="group")  # yes
p.independent("visits", ["customer_id"])  # no
```

On the command line, `ithax-ml split` prints the question with both answers: `ithax-ml roles visits customer_id=group` or `ithax-ml roles visits --independent customer_id`.

If an id is there only a few times too often, the split warns: remove these copies, or use Group. Columns that only count the rows, such as `rowid` or the `rownames` that R writes, are no input unless you choose them, and neither is `from_table`, the name of the stacked table a row came from. When rows are compared to find copies, columns that count the rows and columns with the use Not used do not take part. If copies of rows to learn from are among the test rows, the split and the result say how many: remove them on the Data page and split again. A target can be made by a formula. The split then names the columns it was made from, because they give the answer away.

**Name the outcomes.** When the same outcome is written in several ways, such as "Oslo" and "OSLO", a model learns each as an outcome of its own. "Choose what to predict" asks about spellings that look alike, and under "Names of the outcomes" every outcome can get another name. Two with the same name are joined. An empty name means unknown: those rows are not used. The table stays as it is, a new split is needed, and outcomes of later rows may still use the old names.

```python
p.outcomes("cities")  # every outcome with its rows, and which look alike
p.outcomes("cities", {"OSLO": "Oslo", "not sure": None})
```

On the command line: `ithax-ml outcomes cities --name OSLO=Oslo --unknown "not sure"`.

**Several answers in one cell.** A cell such as "asthma; diabetes" counts as one label, and every combination as another. With `text="answers"` for that column, each answer gets a column of its own, whatever the order in the cell. What stands between the answers is found: a semicolon, a vertical bar, a line break or a comma. The model form asks when a column looks like this. "Automatic" splits by itself, but never at a comma, because "Oslo, Norway" is one answer.

**Pieces of letters.** In a column of names or product codes, nearly every spelling is a label of its own, and "Jonson" has nothing to do with "Johnson". With `text="pieces"` the model compares pieces of three and four letters instead, so texts written almost alike get almost the same numbers. The pieces are reduced to 30 columns. The model form asks when most spellings occur only once. Results are better for some models and worse for others, so compare with a run without; "Automatic" never chooses it. Reasons and importance speak of the text as a whole. The model file holds the pieces, which can be parts of real names, and the model card says so. If the wrong spellings are few, joining them on the Clean page is better.

```python
p.train("lightgbm", prep={"columns": {"name": {"text": "pieces", "piece_columns": 50}}})
```

`piece_from` and `piece_to` set the letters of a piece, `max_pieces` how many are known (5,000). On the command line: `--prep name:text=pieces`.

**Parts of a date.** A model sees a date as one long number and cannot tell morning from evening. With `dates="parts"` it also gets the hour and the weekday, and the month when the rows to learn from cover twelve months or more. With a split by time the date itself is left out, since every later date is one the model has never seen. Times with a zone are turned into UTC when a file is read, so hours are UTC then, not local time.

```python
p.suggest_prep()  # which columns look like this, and the settings that help
p.train("logistic", prep={"dates": "parts", "columns": {"conditions": {"text": "answers"}}})
```

On the command line: `--prep conditions:text=answers --prep dates=parts`.

**Prepare the columns.** Missing numbers are filled, labels are encoded and numbers are scaled without asking. For more, let the training rows decide, or set it yourself. Look first:

```python
p.preview_prep("logistic")  # what automatic preparation would do to each column
a = p.train("logistic", prep="auto")
b = p.train("logistic", prep={"outliers": "iqr", "columns": {"Fare": {"transform": "power"}}})
a["preparation"]  # what was done, and in how many folds each column was kept
```

| Setting | Values | What it does |
| --- | --- | --- |
| `outliers` | `keep`, `iqr`, `far`, `percentile` | pulls extreme numbers in to a limit: 1.5 or 3 times the middle range, or the outer 1%. The limit also holds for new rows |
| `scale` | `standard`, `robust`, `minmax`, `off` | what models other than trees see: distance from the average in standard deviations, from the middle in quartile distances (a few extreme values then do not change the unit, but stay extreme; `outliers` tames them), or 0 for the lowest and 1 for the highest value |
| `transform` | `none`, `auto`, `power` | pulls in a long tail (Yeo-Johnson); `auto` only for skewed columns; trees ignore it |
| `bins` | 0, or 2 to 20 | puts a number in groups of about equal size |
| `categories` | `labels`, `target`, `auto` | one column per label, or the average target per label; `auto` averages above 20 labels |
| `text` | `auto`, `words`, `labels`, `answers`, `pieces` | counts words (TF-IDF); `auto` for columns that hold sentences; `answers` and `pieces` are explained above |
| `interactions` | 0 to 50 | adds up to this many products of two numbers, if they add something |
| `select` | `all`, `auto`, a number | drops constants, near copies and columns that do no better than a shuffled copy; or keeps the best few |
| `copies`, `alike` | `keep`, `drop`; 0.8 to 1 | of columns that say the same, such as a country and its code, `drop` keeps the one with fewer blanks. They say the same when, in 98% of the rows, each label of one goes with one label of the other, in both directions; for numbers it is the correlation. The target is not looked at |
| `groups` | 0, or 2 to 50 | puts similar rows together and tells the model which group a row is in |
| `unusual` | yes or no | tells the model how unusual the whole row is compared with the training rows |
| `pca` | a share or a number | mixes the numbers into fewer components |
| `squeeze` | 0 to 100 | adds this many columns that sum up the whole row: the narrow middle of a network that learns to rebuild each row (autoencoder), so relations in curves count too. Needs PyTorch for training. On made-up curved data it lowered the error of a straight-line model by 13% and hardly helped trees. `squeeze_layers`, `squeeze_noise` and `squeeze_rounds` change the network. Try `pca` first |
| `numeric_missing` | `median`, `mean`, `common`, `zero`, `estimate`, `auto`, `keep` | fills blank numbers. `estimate` works out a likely value from up to 10 other columns. `auto` decides per column, see below. `keep` leaves them, for tree models only |
| `label_missing` | `own`, `common` | a blank label counts as an answer of its own, or as the most common label |
| `missing_flag`, `max_categories`, `max_words` | | marking blanks, and how many labels and words to keep |

`outliers`, `transform`, `scale`, `bins`, `categories`, `text`, `numeric_missing` and `label_missing` can differ per column. A free text column needs the role `feature`. On the command line: `ithax-ml prepare logistic --auto-prep`, then `ithax-ml train logistic --auto-prep --prep Fare:bins=5`. In the browser, open "Preparation" and press "Show what this does".

**Keep the preparation with the table.** `p.prep("passengers", "auto")` stores the settings, and every new run that brings none of its own uses them. In the browser: Data page, "4 Prepare for models". `p.prep("passengers", None)` goes back to the standard ones, and `prep={}` uses the standard ones for one run.

**Let whole rows count.** `groups` and `unusual` look at all columns together, which a linear or logistic model cannot do by itself. They never see the target, and are learned again in every fold like the rest. The run shows the groups with their size, their average target and how stable they are, and the average target from the most ordinary to the most unusual rows. Tree models find most of this alone, so compare with a run without them.

**Try preparation settings too.** Put `prep.` before the name. Every combination with the model settings is scored on the same folds, at most 200 in all:

```python
t = p.tune("logistic", {"C": [0.1, 1], "prep.groups": [0, 4, 8], "prep.outliers": ["keep", "iqr"]})
t["spec"]["prep"]  # the preparation of the best trial
```

On the command line: `ithax-ml train logistic --grid prep.groups=0,4,8`. In the browser, open "Try other preparations too" and tick some. A chart shows which values did well. Settings for single columns cannot be tried this way, and forecasts have no preparation. With many trials the best score is a little too good, because it was picked for being the best; the locked test rows give the honest one.

**Let the app find good settings.** Without a grid, `tune` searches by itself. The usual settings come first, and each round of trials learns from the ones before:

```python
t = p.tune("lightgbm", trials=40, minutes=10)
t["tuning"]["said"]  # what it gained over the usual settings, and whether that can be chance
p.usual_space("lightgbm")  # where each setting is looked for
p.tune("lightgbm", space={"num_leaves": {"from": 8, "to": 64}, "prep.outliers": ["keep", "iqr"]})
```

`space` names the only settings to try, each with a range or a list of values. The search ends at the first limit it reaches: at most 200 trials, 40 if you say nothing. The number of cores does not change what is found, unless `minutes` ended the search. The minutes include training the best model on all rows: trials that still run when the time is up are stopped, and the run says how many. Only the first trial and the last training are finished however long they take, and the run says so when that took longer than the limit. `trial_seconds=60` stops any trial whose folds together take longer than that; the search then looks elsewhere. To be able to stop a trial, the app trains in processes of its own, which takes a few seconds to start. When the memory has no room for them, the run calls the limit approximate. Forecasts only start no new trial after the time.

**A tuning that was stopped** keeps its finished trials. In the browser, the message and "Jobs" in the menu say how many there were, and "Use its settings" fills in the form with the best one. On the command line, the first Ctrl+C ends the search and keeps the best model so far; the second one stops at once. After that, or after a crash, `ithax-ml runs` names the file in the folder `searches` of the project with all finished trials.

**Go on with a search.** A finished search, or one that was cut off, can try more: "Continue this search…" on the run, `p.tune(continue_from=12, trials=20)`, or `ithax-ml train --continue 12 --trials 20`. For one that was cut off, name its file; without a number of trials it does what was left. It learns from the old trials and ends as if there had been no break. Rows, columns, score and all other settings stay as they were; only the values to try can change (`space`). The best trial is trained once more: when it does not give its old score, because a package changed, the app refuses to mix old and new trials.

**Take one trial.** A trial that is nearly as good and much faster, or easier to explain, can be the better choice, and the run names one when there is one. "Train trial 7" below the list of trials, `p.train(from_trial=(12, 7))` or `ithax-ml train --from-trial 12:7` makes it a run of its own.

**Let the app find the model.** `p.tune()` tries several kinds of models. All start with their usual settings, and the weaker half drops out after each stage. `models=["logistic", "lightgbm"]` limits the kinds, and `stack=True` tries the best three together at the end. What to aim for and how much outcomes count are asked once for all kinds, such as `params={"class_weight": "balanced"}`. Kinds that cannot do it are left out, and the run says which. A setting for one kind has its name in front: `params={"lightgbm.learning_rate": 0.1}`, or `space={"lightgbm.num_leaves": {"from": 4, "to": 32}}`. On the Model page, open the kind under "Kinds of models".

**A graphics card** takes one trial at a time, while trials on the processor go on beside it. With `params={"xgboost.device": "auto"}` only XGBoost uses it. When the card is missing or full, the processor takes over and the run says so.
 The curved support vector machine is left out above 5,000 rows and the neural network above 100,000 rows, unless you name them.

On the command line: `ithax-ml train auto --minutes 10`, or `ithax-ml train lightgbm --search --trials 40 --range num_leaves=8..64`. In the browser, choose "Find the best model", or a model and then "Search for good ones". "Finish now, keep the best" ends it early without losing anything. The run shows how the search went, the score of each kind, which settings mattered and every trial. When the best value lies at the edge of its range, it says so.

A search is no substitute for better columns or more rows.

**How much of the best score is luck?** The more trials, the luckier the best one, above all with a few hundred rows. So the app repeats the choice up to 500 times on rows drawn at random (whole groups, when the split keeps groups together), and scores each winner on the rows that were not drawn. The run then says, for example, "Best of 40 trials: log loss 0.617. Expect about 0.633 on new rows". Nothing is trained for it, and the winner stays the same. The gain over the usual settings is called clear only when it holds over the folds and over these draws. From 10,000 rows, luck hardly moves the score, so only the gain is checked, and a gain in ROC AUC is never called clear. There is no check for splits by time, forecasts, survival, fewer than five trials, or an own Python score that is too slow for it. The locked test rows still give the final answer.

**Save time on large grids.** With `stop_weak=True`, every combination is scored on the first fold, and only the best third (at least three) goes on to the others:

```python
t = p.tune("lightgbm", {"num_leaves": [7, 15, 31], "learning_rate": [0.03, 0.1]}, stop_weak=True)
```

The combinations that stopped stay in the list with their score on the first fold. The setting needs at least 10,000 rows to learn from, 4 combinations and 3 folds. Otherwise all of them run to the end, and a note says so. A close second can be stopped by bad luck on one fold, so leave it off for a last, careful comparison. On the command line it is `--stop-weak`, in the browser "Save time" below the settings.

Finding groups and unusual rows takes `outliers`, `transform` and `bins`; the other new settings need a target.

Everything is learned again in every fold, so the scores stay honest. With few rows, selection can drop a weak but real column: compare with a run that keeps all of them.

**The table the model gets.** On a run, open "How the columns were prepared" and choose "The table the model gets" under "Show". You see the first 100 learning rows as the model got them, and for each column which input it was made from and what was done. "Save as CSV" and "Save as Parquet" write all learning rows with their row number, fold and target, to the last digit. Test rows are never in it. The preparation was learned from all of these rows together, so own folds made from the file give scores that are too good. You can add the file to the same project as a table. As long as nobody changed it, the app recognises it: test rows that you set aside later stay locked in it, and in what you make from it a person is asked where they cannot be told. A file that was changed, or that is added to another project, is a new table to the app and can show them. So is one that was written before this version. Also `ithax-ml prepared 3 --out table.csv`, or `p.save_prepared(run, "table.csv")` in Python. `p.prepared(run)` gives the rows as a data frame; a file that you write from it yourself is not recognised.

**Check for leakage.** `ithax-ml profile passengers --scoring-table new` warns about columns that nearly equal the target, single values that always go with one outcome (every row that says "Withdrawn" is a non-responder), numbers that alone tell a yes from a no, ids that go with the target, and labels that only exist in the new rows. Nothing is removed for you.

**Is it known before the outcome?** Only you can say. The workbench asks where you choose the inputs and again on a run, with "Yes, I know it before" and "No, leave it out", and does not suggest opening the test rows until you have answered. On the command line a run prints the question. Answer with `ithax-ml roles trial --known-before CLOSED_REASON` or `ithax-ml roles trial CLOSED_REASON=ignore`. The answer is remembered and written in the log. "Change" beside it, or `--not-known-before CLOSED_REASON`, takes it back, and so does leaving the column out. After training, the run names up to three inputs that its predictions rely on most and that you have not answered for, and asks about each once.

**Left out unless you say so.** Columns that name the rows, such as `customer_id`, and columns that were summarised from the same rows as the target are no inputs by default. Tick them, or give them the role `feature`, to use them.

**Combine before you split.** Make the training table with "Combine tables" or `p.save_query`, then set roles and split that table. Do not calculate averages or ranks of the target over several rows in SQL: the test rows would be part of them. New rows to score need the same: `p.combine(..., like="the training table")` does it for new tables, or give the model the original tables.

**Predict from the original tables.** A model that learned from tables that were put together can do that part itself. On Deploy, choose "I have the original tables" under "Rows", and one table for each. Every row of the first table gets an answer. A table that rarely changes can stay the one in the project. A table with earlier rows, such as the visits or payments before each new row, has to reach up to the newest new row. If it ends sooner or begins too late for the time that is looked back, the figures from it can be too low, and the answer says so. Gaps that were usual at training, such as a weekend or a month between results, are no reason for a note. Each table gets the types and fixes it had, except that no row of the first one is removed.

```python
p.predict(run, {"patients": "patients_may.csv", "visits": "visits_may.csv"}, "may.csv")
```

```sh
ithax-ml score --model ill@production --table patients=patients_may.csv --table visits=visits_may.csv --out may.csv
ithax-ml score --model ill@production --inbox arrivals --out results
```

With `--inbox` it waits for subfolders of `arrivals` that hold a file for each table, such as `may/patients.csv` and `may/visits.csv`, and scores each once. The files must have stayed the same for 10 seconds, so that none is read while it is being copied (`--settle` changes that). If a file changes, that folder is scored again. `--once` stops when nothing is left. `ithax-ml drift` takes `--table` too.

This is refused when a row of the first table depends on other rows of it, such as a rank, "earlier orders of this customer" or a blank filled from the row before, because a new file may not hold those rows. The app reads your SQL for this and lets through what it knows to be safe: formulas over one row, joins, and sums, counts, averages, the smallest and largest per id. `first`, `last` and `mode` need an ORDER BY inside them, and rows of another table at the same place in an order, such as two visits on one day, are refused when they differ in a column that the query reads. Add another column to the ORDER BY, such as the time or the number of the visit. The app also puts some rows together twice, as a whole and in two halves. The run says why. In such a case, add the new files to the project together with the earlier rows, and predict from the finished table. It is also refused when one of the tables was itself made from others, or changed after they were put together. Predictions stand in the order of the first file. Columns that nothing uses may be missing from new files. A packed model carries the query and the names, types and fixes of the columns, never rows. An export gets `sources.sql` and `predict.py`, which need DuckDB but not Ithax-ML.

**Read a comparison.** The interval is corrected for folds that share training rows. "Within noise" means the data cannot tell the two models apart. Runs on different splits are not ranked.

**Pick a model.**

| Name | Good for | Know this |
| --- | --- | --- |
| `ridge`, `linear`, `logistic` | a first model that can be read | only sees curves and combinations that you add |
| `random_forest` | a sturdy model that needs little tuning | averages many trees, so it cannot go beyond the values it saw |
| `svm` | smooth curves with a few thousand rows | at most 20,000 training rows; `kernel=linear` has no limit |
| `neural_network` | smooth curves and combinations with many rows | stops by itself when left-out rows stop improving; another machine can give slightly different numbers |
| `lightgbm`, `xgboost` | larger tables with mixed columns | often the best single model; the number of trees is found by itself |
| `stack` | the last bit of accuracy | slow, and harder to explain |
| `custom_network` | a neural network that you draw yourself | needs PyTorch to train, see [Draw a neural network](#draw-a-neural-network) |

**Trees that stop by themselves.** Too many trees learn the rows by heart, and small tables suffer most. So `n_estimators` is `auto`: a fifth of the training rows is left out, trees are added until those rows get no better for 50 rounds, and the model learns again from all training rows with the best number. The run says "Stopped at 48 trees" and draws the curve. The rows that give the score take no part. `max_trees` (2,000) and `patience` (50) are under "When the trees stop", and a number such as `n_estimators=200` works as before.

**A range around a predicted number.** A model for numbers also learns how far off it usually is: "240, between 205 and 280 (8 in 10)". On average 8 of 10 real values lie inside. Rows that are hard to predict get a wider range.

```python
r = p.train("lightgbm", range=0.9)  # 0.5 to 0.99, "off", or {"share": 0.9, "width": "same"}
r["range"]["inside"]  # the share of validation rows that lay inside
p.predict(r, "new.csv", "out.csv", output="range")  # adds price_low and price_high
```

On the command line: `--answer-range 90` for training and `--output range` for scoring. In the browser: "Range around each answer" under "More", and "Write" on Deploy. The errors come from validation rows, so the model had not seen them; groups stay whole, and with a split by time only the latest two windows count. It takes at least 50 validation rows, and 20 groups when the split is by group. A model that aims for a level (`quantile`) has no range. The range holds on average over many rows, not for each kind of row, and not after a change that comes later: "Record of use" shows whether it still holds. For the target on another scale, both ends are turned back, so they need not lie equally far from the answer.

**Combine models.** A stack trains the models you choose and averages their answers. How much each one counts is learned from training rows that the models had not seen.

```python
s = p.train(
    "stack", params={"models": ["logistic", "random_forest", "svm"], "random_forest.n_estimators": 500}
)
s["members"]  # each model: its share in the stack and its score alone
p.tune("stack", {"models": ["logistic+svm", "logistic+random_forest"]})  # which mix is best?
```

`"combine": "average"` counts all models equally and is about six times as fast. Models of different kinds help each other most. On the Model page, "Is the stack better than its models?" shows if the extra work pays; when the gain is within noise, use the best single model. On the command line: `ithax-ml train stack --param models=logistic+random_forest+svm`.

**Look closer.**

```python
p.side_by_side(a, b)  # what was set otherwise, and on how many rows both, one or none was right
p.slices(a, "Sex")  # scores per group, each with its 95% range
p.weak_spots(a)  # groups that could be predicted better
p.largest_errors(a)  # the rows it got most wrong, with what it read there
p.out_of_fold(a)  # a polars table with every validation prediction
a["explanation"]  # permutation importance, coefficients or gain
```

The same on the command line: `ithax-ml compare 1 2 --detail`, `ithax-ml slices 1 Sex`, `ithax-ml weak 1` and `ithax-ml errors 1`. In the workbench they are on the Model page, in "Compare in detail", "Is it equally good for everyone?" and "Show the largest errors".

**What a weak spot is.** A group with a large error need not be a fault of the model, because some groups are harder to predict. So the validation rows are cut in two halves. The first picks the five groups that are worst beside a simple guess for the same group, and learns a correction for each. The second tells whether that correction lowers the error by more than chance. Groups that are only harder stand below, under that name. With 3,000 rows, a group in which the model is right the wrong way round was found nearly always and a small shift in half of the cases, so finding none does not mean that there is none. A group by a column that the model does not have is marked: "is not an input".

**The simple guess** that every run is compared with is the best single number for its score: the average for RMSE, the middle value for MAE. Runs from earlier versions were compared with the average, and still say so.

**Explain one prediction.** The result starts at the same value for every row and lists how much each column pushed the prediction up or down (SHAP values).

```python
p.largest_errors(a)  # the rows worth explaining first
p.explain_row(a, id=12)  # or row=12, or table="new" for new rows
p.partial_dependence(a, "Age")  # the average prediction as one column changes
```

For two classes the pushes are in log-odds, because only there do they add up. With three or more classes, add `outcome="gold"` to choose the class (`--class gold` on the command line); the pushes are then scores against the average of all classes, so a chance can fall although its pushes add up to a gain, if another class gains more. Linear models compare a row with the average row. Boosted trees use the values that LightGBM or XGBoost compute. A random forest for two classes is explained in chances instead of log-odds. For an SVM with curves, a neural network, a stack and a random forest with three or more classes the values are estimated against 24 typical rows: they still add up exactly, but the credit of one column is approximate. Slow models get fewer sample rows, and the result says so. Locked test rows are not explained. All of this describes the model, not what causes the outcome, and columns that move together can share or swap credit. On the command line: `ithax-ml explain 1 --id 12` and `ithax-ml effect 1 Age`.

**Try a row by hand.** Change values and see what the model says then, beside its first answer.

```python
p.try_row(a, {"Age": 70}, id=12)["said"]  # 'Chance of "yes": was 63%, now 41%.'
p.try_row(a, {"Age": None})  # from a typical row, with a blank age
```

On the command line: `ithax-ml try 1 --id 12 --set Age=70`. In the browser, choose "Or type a row" under "Why did one row get its prediction?", or "Type a row by hand" under "Rows" on Deploy. It starts from a typical row (the middle value or the most common label) or from a row the model learned from; a locked test row is refused. You are told when a value lies outside of everything the model has learned from, or when a label or a blank is new to it. This shows what the model says, not what would happen if you changed it. Nothing you type is kept, in no file and no log, unless you add the result to the report. A forecast needs a whole history, so it cannot be tried this way.

**Explain the whole model.**

```python
p.importance(a)  # three measures side by side: shuffled, average push, gain
p.explain_rows(a)  # how far each column pushes predictions, and which way
p.shap_values(a)  # one line per row and one column per input, as a polars table
```

The measures answer different questions. *Shuffled* is what the validation score loses without the column. *Push* is how far the column moves predictions, right or wrong. *Gain* is what the trees used while learning, and it favours columns with many different values. Two columns that say much the same hide each other when one is shuffled alone, so they are also shuffled together (`groups`). On the Model page, "Rows with the same reasons" is a clustermap of SHAP values. On the command line: `ithax-ml importance 1`, `ithax-ml explain 1`, and `ithax-ml explain 1 --out shap.csv` for all rows. In all of these, `churn@2` instead of a run number explains a registered model.

**Use the test rows once.** `p.final_evaluation(a)` records the look before it opens the rows. A second look at rows from the same file gets a warning, also after a new split.

**Read the test score with its range.** The result says for example "RMSE on the test rows: 21.4, between 19.8 and 23 (95% range). The average: 35.2. Clearly better." The range shows how much chance is in the score. With few test rows it is wide. The same is done for the lead over the simple guess, and `range["verdict"]` is `passed` when the whole range is better, `failed` when it is worse, and `unclear` in between. Only `passed` meets the check before a promotion. There is no range for fewer than 30 test rows or 20 groups, for the median or largest error, or for a forecast, which is tested on one stretch of time. When the score is further from validation than chance explains, the result says so: the test rows differ from the others, or an input knows the answer.

**More than two classes.** Nothing extra to set: a target with 3 to 100 labels trains the same models, and each class gets its own probability. The most likely class is the answer, so there is no threshold.

```python
run = p.train("lightgbm", metric="f1_macro")
run["curves"]["classes"]  # precision, recall, F1 and ROC AUC per class
run["curves"]["matrix"]  # real classes in rows, predicted classes in columns
p.predict(run, "new.csv", "out.csv", output="both")  # adds one probability column per class
```

`accuracy` hides rare classes. `balanced_accuracy`, `f1_macro` and `roc_auc_macro` count every class the same. `brier` adds up the squared errors of all classes, so it goes up to 2. The usual split needs enough rows of each class for every fold; it names the classes that are too rare.

**Learn a target of numbers on another scale.** Prices, sales and views often have a long tail: many small values and a few very large ones. The Model page says so, and "Try both" trains with and without the logarithm. Scores, predictions and explanations stay in the units of the target.

| Scale | For | Command |
| --- | --- | --- |
| `log` | Values above 0 with errors that grow with the value | `--target-scale log` |
| `both_sides` | Zeros and values below 0, such as profits and losses | `--target-scale both_sides` |
| `share` | Values between 0 and 1 | `--target-scale share` |

The answers stand for the average or for the middle (`--answer average` or `middle`). On a logarithm a model finds the middle, and sums of its answers come out a quarter or more too low. For the average, Ithax-ML adds a correction that it learns from training rows the model had not seen. That is the usual choice when you choose by RMSE or R²; for other scores it is the middle, which has the smaller typical error. Learning the correction takes up to six times as long. It is uncertain with fewer than 100 rows, or when a few values hold most of the sum, and the run then says so.

```python
p.look_at_target()  # is there a long tail, and which scales fit?
p.train("ridge", target_scale="log")  # average for RMSE
p.train("ridge", target_scale={"scale": "log", "answer": "middle"})
p.train("lightgbm", grid={"target.scale": ["none", "log"]})  # try both
```

Counts and amounts with many zeros do better with the goals `poisson` and `tweedie`, which work with ratios already. A support vector machine aims near the middle by itself, so for RMSE and R² its answers get the same kind of correction. `log_target=True` is the older setting: the logarithm of 1 + the value, answering with the middle. Forecasts still use it. The metrics `rmsle` and `mape` measure relative errors.

## Draw a neural network

On tables, boosted trees are often as good as a neural network or better, and quicker. Train one first, so you know what a network has to beat.

**Install PyTorch.** Only training needs it: `uv tool install --torch-backend auto "ithax-ml[networks] @ https://github.com/Gravelaw/LowcodeMLtoolkit.jl/archive/main.zip"`. Name your other extras again, such as `[gpu,mcp,networks]`. `--torch-backend auto` chooses the build that fits your graphics card; without it, Windows gets the build for the processor only. `ithax-ml gpu` then says if networks can use your card. A network learns on the processor unless you change "Runs on".

**Draw it.** On the Model page, choose "Build a neural network".

1. Begin with one of the ready-made networks. Each can be trained as it is.
2. Click a block at the left to add it after the chosen one, or drag it onto the canvas. On an arrow, it goes in between. To draw an arrow, drag from the dot below a block.
3. The number beside each arrow is the size of what goes along it. When something cannot work, the page says why and mostly has a button that repairs it.
4. "Save" makes a new version. "Train it" saves too, and opens the Model page with the network chosen.

Everything works without a mouse too: the list "Keys" at the right names the keys.

**Set every block.** Click a block, and its settings are in the panel at the right: the main ones first, the others under "More settings". There you can leave out the constant (bias), choose how the weights begin, give the block a stronger or weaker penalty for large weights than the rest, let it learn faster or slower, or let it keep the weights it begins with. Normalize works over the rows of a step, within each row, or by the size of each row (RMS), and has its momentum and epsilon there, Attention its dropout, Leaky ReLU its slope. The usual values are good ones. A changed setting names the usual value and has a button that brings it back. On the drawing, "2 changed" counts those under "More settings". A block of your own shows the settings of the blocks inside it. For one run only, change them on the Model page under "Settings of its blocks", also as a list of values to compare. `ithax-ml network list` names all settings.

**Let numbers go in as ranges.** "One line per column" can take a number with one weight, as waves, or in ranges. For ranges, each column is cut so that about as many training rows fall into each, 16 unless you change it. A network then follows jumps and bends more easily. The cuts come only from the rows it learns from, and are not learned. The run lists them in the units of the column. Values beyond them are followed in a straight line, and predictions come with a note that says how many there were. On six real tables, ranges helped a lot on two (planets and video views, 22% and 12% less error) and not on the other four. So it is worth a try when a boosted tree beats the network.

**Choose the loss.** The loss is what the network makes small while it learns. It is a setting of the block "Answer", and the drawing names it. Only what suits the target of your project is offered:

| The target | Loss | It aims for |
| --- | --- | --- |
| classes | `cross_entropy`, the usual one | true chances |
| | `focal` | rows that it still gets wrong, which helps when one outcome is rare. Its chances are no real shares then, and the run says so |
| numbers | `squared`, the usual one | the average |
| | `huber` | the average, with extreme values counting less |
| | `absolute`, `quantile` | the middle, or a level such as 90% |
| | `percentage` | small errors in percent |
| | `poisson`, `tweedie` | counts, or amounts with many zeros. The answer is always above 0 |

The score that compares runs is another choice. You make it with "Choose by" on the Model page, and it can be any score, whatever the loss is. For numbers, "What to aim for" on that page can also put another loss above the one in the drawing, for this run alone. In Python that is `params={"output.loss": "focal"}` for a setting of the drawing, or `"objective": "absolute"` for the run.

**Learn the rows first.** With few rows, a network can first learn to give the rows back, with some of their values hidden, and only then look at the target. Its layers then begin with what the columns have in common. Set "Rounds of learning the rows first" on the Model page to 50, or `params={"rebuild_first": 50}`; it is off unless you do. `noise` and `noise_kind` say how much is hidden and how. In four trials with 150 and 600 made-up rows the error fell by 2% to 15%. It takes up to four times as long.

**Let several networks answer together.** "Members" in the block "Answer" trains several small networks in one drawing, and the answer is their average, which is usually steadier than a single one. The members share almost all weights: each has only its own factors behind the first block and its own last step, so 8 members are hardly larger than one network. They do take longer, up to 8 times for 8. On six real tables, 8 members had a lower error than one network on every one: between 8% and 14% lower on four (cancer, planets, video views, card fraud), and hardly lower on two (diabetes, chess). A boosted tree was still better on planets and video views, and far quicker. 8 is a good start on a processor and 32 on a graphics card. In Python that is `params={"output.members": 8}`. The PyTorch code has a function `together` that takes the average.

**Read the last readings of a log in order.** An average hides whether something climbed, or what came before what. A network can read the readings one after the other:

1. On "Combine tables", choose "A summary of the time before" and tick "the last ones" for the columns of the log. Up to 100 readings then stand side by side, such as `speed_back_1` for the latest, with how long ago each one was. None is from after the time of the row. See "The last rows side by side".
2. Begin with the ready-made network "Readings over time". Its block "Readings" finds these columns by their names and puts them in order. You can also choose them, and how many to read.
3. "Memory" goes through them from the oldest to the latest and keeps what matters, as a GRU or an LSTM. "Sliding window" looks at a few neighbours at a time and is quicker. "Attention" compares every reading with every other one, and knows their order when you set "Order of the lines" to waves or learned.

A row with few readings, or none, is no problem: what is not there is skipped. All other steps stay as they are, because the readings are ordinary columns, and a boosted tree can use them too.

Train that tree first, and give it averages as well. On made-up machines with 20 readings of two sensors, a tree was nearly as good as a network when the level or a trend decided (ROC AUC 0.82 and 0.79 against 0.84 and 0.81). When it mattered which sensor jumped first, Memory reached 0.96 and the tree 0.89, and averages alone told nothing. More readings take longer: 100 of two sensors for 1,500 rows took about a minute, and the tree 10 seconds. With many readings, what the model relies on is measured on fewer rows, and the run says on how many.

**Put a network in the place of another model.** Choose the network under "Model" and leave the rest: the inputs, the preparation, the logarithm of the target, the split, the score, the threshold and what the model aims for stay. So do all steps after the training, from comparing and explaining to versions, scoring and live use. Two things differ. A tree can read blanks and a network cannot, so with "Leave missing" it gets the middle value and a column that marks the blanks. And a network of your own cannot be part of a stack or an average, or predict survival.

**Make a block of your own.** Choose several blocks with Shift, then "Make one block…". It takes their place, can be repeated up to 20 times, and stands in the list of blocks in every project on this computer. A network holds a copy, so a later change to the block changes no network until you say so there.

**Prepare the table.** Networks mind extreme values, very different scales and rare labels, and trees do not. The page looks at your table and says what to change, with a button that does it. The steps are learned from the training rows, as always.

**Train it.** The left-out rows of each fold decide when to stop, and the rounds with the best score on them count. The run shows the curves of both, the drawing, and the size of each layer. When the training curve falls and the other one rises, the network learns rows by heart: use fewer units, more Dropout or a larger penalty. Another computer or a graphics card can give slightly different numbers.

**Follow its advice.** Under "How the network learned", one sentence says how the training went: the steps were too large, the error was still falling at the last round, it learned its rows by heart, or it looks normal. Where one setting should help, a button copies the run with that setting changed. The form shows the old and the new value, and "Put the old value back" undoes it. "Add to report" under the curves keeps the sentence and the suggestion too. Nothing is trained until you press "Train". "Step size and gradient" shows how large the steps were in each round and how strongly the errors pulled.

**See whether it is better.** Under "Compare with", a boosted tree with its usual settings is chosen, and the run that you change next, or the version of the drawing before this one. They learn from the same rows, folds and inputs, with the same preparation. What was trained in the same way before is not trained again. The run then says for each of them "Clearly better", "Clearly worse" or "No clear difference", with the difference, its 95% range, what was changed and the time. A run that won a search is never called clearly better, because it was chosen for its scores on these same rows. "Add to report" keeps the comparison. In Python and on the command line, name them yourself:

```python
run = p.train("custom_network", params={"network": "churn"}, beside=["tree", "churn@1", "0003"])
p.beside(run)  # how it does against each of them
```

`ithax-ml train custom_network --param network=churn --beside tree --beside 3` does the same. `tree` and the number of a run work beside every kind of model.

**Change how it learns.** These are under "Settings of the training". The usual size of a step follows the way of learning: 0.001 for AdamW and 0.05 for SGD. SGD also has its momentum. A gradient longer than 1 is shortened, and you can change that limit or take it off with 0. When a few values of the target are extreme, choose the loss "Huber" in the Answer block, or "The average, extreme values count less" under "What to aim for" (`objective=huber`). An error then counts squared up to a distance of 1 usual spread (`extreme_from`), and only in proportion beyond it.

"Search for good ones" also tries the settings of the blocks, and a grid can compare several networks.

A run keeps the drawing it learned with, also when you change or delete the network later. Versions, scoring, drift and the export work as for other models, and none of them needs PyTorch.

```python
p.networks()  # yours, the ready-made ones, and the blocks
p.save_network("churn", p.network("careful"))
p.check_network("churn")  # sizes, problems and what to change
run = p.train("custom_network", params={"network": "churn", "dense_1.units": 32, "dense_1.bias": "no"})
p.tune("custom_network", trials=20, params={"network": "churn"})
p.train("custom_network", grid={"network": ["churn@1", "churn@2"]})  # which drawing is better?
print(p.network_code("churn"))  # the same network as PyTorch code
```

A network is plain JSON with `nodes` and `edges`, in the folder `networks` of the project. On the command line, `ithax-ml network start careful churn` begins, `show` and `save` let you change it in an editor, and `check` looks at it. Then: `ithax-ml train custom_network --param network=churn`. An AI assistant can draw, check and train networks as well.

Networks read tables and predict a number, a class or [the next periods](#forecasting). They can also read the last readings of a log, see above. Images and texts are not possible yet. A network cannot be part of a stack.

## Keep work for your other projects

What you set up once can be used in every project on this computer. Four kinds of things can be kept, each behind a button "Saved…":

| What | Where the button is | What is kept |
| --- | --- | --- |
| Fixes and new columns | On the Clean page, beside "Choose a fix" | The steps, and which kind of column each one needs |
| A preparation | Under Preparation, beside Automatic and Basic | All settings, also those for single columns |
| Values to try | Under "Where to look", when you search for good settings | The model, the values, the limits, and the settings that stay |
| Blocks of a network | On the page of the networks | The blocks and their settings |

**Save one.** Press "Saved…", then "Save…", and give it a name. Rows and learned numbers are never saved. Values that you typed into a fix do go along, such as a label you replaced, so they are shown first. Fixes with Python of your own cannot be saved.

**Use fixes in another table.** When a column has another name there, the most similar one of the right kind is suggested, and you choose. Five finished rows show what comes out before anything is saved.

**Versions.** Saving under a name that is there makes the next version. A version never changes, and its number is never used again. A project keeps its own copy of what it uses, so it works the same after you delete a saved thing. When a newer version is there, the page says so and changes nothing by itself.

**Compare preparations.** Under "Try other preparations too", tick saved ones. Each is tried whole, on the same folds. This works beside fixed settings, not in a search.

**On another computer.** "Save as a file" writes one version to a small file, and "Add from a file…" reads it there.

```
ithax-ml saved fixes bills orders --only 1,3      # fixes 1 and 3 of the table orders
ithax-ml saved use bills invoices --column "amount=Amount due" --try
ithax-ml saved preparation customers orders
ithax-ml train lightgbm --prep-from customers@3   # version 3; without @3 the newest
ithax-ml saved search wide 0004                   # the values that run 0004 tried
ithax-ml train lightgbm --search-from wide
ithax-ml saved list
ithax-ml saved file fixes bills bills.json        # and there: ithax-ml saved add bills.json
```

```python
p.save_for_all("fixes", "bills", table="orders")
q.use_fixes("invoices", "bills", {"amount": "Amount due"})
q.train("lightgbm", prep="customers@3", search="wide")
q.train("lightgbm", grid={"prep": ["auto", "customers", "careful"]})
```

They are in the folder `.ithax-ml` of your home folder, or in the one that `ITHAX_ML_HOME` names. An AI assistant can save and use them too, and asks you before it deletes one.

## Scores: which one to choose, and your own

The first score in the list is used unless you choose another, with `metric=` or "Choose by". Every run is scored with all of them, so you can rank by another one later. `ithax-ml metric list` shows them all.

| You predict | Scores |
| --- | --- |
| yes or no, from the chance | `log_loss`, `roc_auc`, `pr_auc`, `brier` |
| yes or no, from the answer | `accuracy`, `balanced_accuracy`, `precision`, `recall`, `specificity`, `f1`, `f2`, `f05`, `mcc`, `kappa` |
| 3 or more classes | `log_loss`, `roc_auc_macro`, `accuracy`, `balanced_accuracy`, `f1_macro`, `f1_weighted`, `f1_micro`, `precision_macro`, `recall_macro`, `top_2_accuracy`, `top_3_accuracy`, `top_5_accuracy`, `mcc`, `kappa`, `brier` |
| a number | `rmse`, `mae`, `median_ae`, `max_error`, `mape`, `r2`, `rmsle`, `quantile_10`, `quantile_90`, `poisson`, `tweedie` |
| the next periods | `mae`, `rmse`, `wape`, `smape`, `mase`, `bias`, `quantile_10`, `quantile_90` |
| groups | `silhouette`, `davies_bouldin`, `calinski_harabasz`, and `bic` for a Gaussian mixture |

A score is left out where it has no meaning: `mape` when a real value is 0, `poisson` and `tweedie` when one is below 0.

**Let the model learn for the score.** Choosing a score only picks the best run. Some models can also learn for it, and the form offers that with "Use it":

```python
p.train(
    "lightgbm", metric="quantile_90", params={"objective": "quantile", "quantile": 0.9}
)  # 9 in 10 stay below
p.train("quantile", params={"quantile": 0.5})  # a straight line through the middle, ignores outliers
p.train(
    "glm", metric="poisson", params={"family": "poisson"}
)  # counts, or "tweedie" for amounts with many zeros
p.train("logistic", metric="recall", params={"class_weight": "balanced"})  # a rare outcome counts more
```

**Chances after weights.** With `class_weight`, a model learns as if the rare outcome were common, and its chances come out far too high. They are corrected afterwards, so 30% again means 30 of 100 cases. The answer is then yes from where the weights balance: with 6% yes and balanced weights, from 6%. The run says from which chance. `calibrate="no"` leaves the chances as they are, and `"yes"` also corrects models without weights and those with three or more outcomes. Training takes up to six times as long. In the browser it is "Correct the chances" under More.

With a column of weights, such as survey weights, trees and networks follow the weights only in part. When the rows of one outcome weigh more than those of another, their chances are corrected in the same way. Before, a random forest said 7% on average where 3.6% was right.

**Made-up rows (SMOTE).** Instead of weights, a model can learn from invented rows of the rare outcome, each between a real one and one of its nearest neighbours:

```python
p.train(
    "lightgbm", smote=True, beside=["weights"]
)  # as many as of the most common outcome, and once with weights
p.train("lightgbm", smote={"neighbours": 5, "share": 0.5})  # half as many
```

It is off, and weights stay the advice: in studies made-up rows seldom ranked cases better, and they bend the chances, which are then corrected as above. The rows are made from the training part of each fold alone. Validation and test rows are always real, and so are the rows that say when to stop and how to correct the chances. Whole numbers stay whole, labels take the most frequent one among the neighbours, and with the use Group a neighbour is always somebody else. The run says how many rows were made up. It cannot be combined with `class_weight` or with a stack. In the browser it is an answer to "How much outcomes count", and on the command line `ithax-ml train lightgbm --smote 50% --beside weights`.

**Average of several models.** One LightGBM or XGBoost model depends a little on luck, because each tree draws its own rows and columns. An average of several, each with another seed, depends on it less:

```python
p.train("lightgbm", params={"subsample": 0.8, "colsample_bytree": 0.8}, seeds=10)
```

This helps most with a rare outcome, and takes ten times as long. The models are averaged on the scale on which their trees add up, so the reasons for an answer still add up too. All of them are saved in the run, and scoring, HTTP, streams and the export use them together. Each one finds its own number of trees, and the chances of the average are corrected, not those of each model. A search or a grid tries its trials with one seed each and averages only the best one. Models only differ when each tree gets a part of the rows or columns, so set `subsample` and `colsample_bytree` to 0.8. Otherwise all models are the same: only one is kept, and the run says so. The browser fills in both when they are 1. Other kinds of models, stacks, survival and forecasts refuse it. In the browser it is "Average several models" on the Model page, and on the command line `ithax-ml train lightgbm --seeds 10`.

**One direction per column.** When you know that a higher price never sells more, say so, and the model cannot learn the opposite from chance:

```python
p.train("lightgbm", directions={"price": "down", "stock": "up"})
```

While all other inputs stay the same, the answer then never moves the other way as the column grows. A blank is not part of that promise, and when blanks of another column are estimated from this one, rows with such a blank are not either; the run then says so. A column with a direction is never left out as a copy of another. In a random forest each split then chooses from all columns. It works with LightGBM, XGBoost and the random forest, for numbers and for two outcomes. Boosted trees usually lose less by a direction than a forest. With LightGBM it does not work when the model aims for the middle, for errors in percent or for a level; XGBoost can do that. A column with a direction cannot be put in groups or become part of a product, a component or a group of rows. In the browser it is "One direction per column" on the Model page, and on the command line `--direction price=down`.

A column cannot be given a weight: trees only ask "above or below", so it would change almost nothing. Leave a column out, give it a direction, or weigh rows.

**Choose where yes begins.** With `threshold="best"`, the model says yes from the chance where the chosen score is best on validation rows. The run shows the score for every threshold.

**When yes is rare.** Below 5% yes, the app says so, because a model that always says no then looks good by accuracy. Say how many rows you can handle, such as 20 calls for every 1,000 customers:

```python
run = p.train("lightgbm", metric="pr_auc", handle="20/1000")  # yes for the 2% with the highest chances
p.limit(run, handle="50/1000")  # what 5% would find, without training again
```

The run says what that brings: "You would handle 80 of 4,000 rows, find 5 of the 50 with "yes", and 75 would be false alarms." On its page, "Rows you can handle" tries other numbers, and the table and two curves follow: how much is found for the work, and how pure the top of the list is. "Use this limit…" fills in the form for a new run, because a finished run never changes. The numbers come from validation rows, so new rows vary, more so when fewer than 50 rows have a yes. In use, "Models in use" compares how often the model said yes with what you planned. On the command line: `ithax-ml train lightgbm --handle 20/1000` and `ithax-ml limit 3 --handle 50/1000`.

**Rows that stand for more than one.** In a survey a row can stand for 10 people and another for 200. Say so with the role `weight`, or in the browser in the second step of "Change target or columns…":

```python
p.roles("people", bought="target", survey_weight="weight")
p.split("people")
run = p.train("logistic")
p.train("logistic", learn_weight=False)  # learn without, to compare: the scores still use the weights
```

The model then answers for the population and not for the sample, and the run says what the weights change: "Log loss 0.12 with the weights in 'survey_weight'; 1.08 if every row counts the same. 2,009 rows, about as precise as 1,259 equal ones." Only proportions matter, so 1 and 20 are the same as 0.1 and 2. New rows need no weight; if a file has the column, drift and live use count by it. Weights are for how many cases a row stands for, not for how important it is. Trees and above all random forests hold on to uneven weights less well than a logistic regression, so compare the average chance with what you know. An own score in Python gets the weights as an argument `weight`; without one it cannot decide. Weights do not say how a survey chose its areas: give rows of one household or area the role `group`. Groups with k-means count rows by the weight too: shares and averages are then those of the population. A Gaussian mixture and the methods for unusual rows cannot, and say so; `learn_weight=False`, or `--no-weight`, goes on without. Forecasts and time until something happens refuse weights, and tests on Explore ignore them and say so. On the command line: `ithax-ml roles people survey_weight=weight` and `ithax-ml train logistic --no-weight`.

**Each ID counts once.** One patient with 500 rows would count as much as 100 patients with 5. When the table has a column with the use Group, a ready choice stands beside the weight columns: each ID counts once, so a row weighs 1 divided by the rows of its ID. The app offers it when a few IDs have most of the rows. The model and its scores then tell about patients, and not about rows. The share set aside for the test is then a share of the patients too. A row without an ID counts as one of its own.

```python
p.roles("visits", sick="target", patient="group", each_id_once=True)
```

On the command line: `ithax-ml roles visits patient=group --each-id-once`, and `--no-each-id-once` to take it back. Rows to be predicted need no ID; if a file has one, drift counts each ID once too.

**Make your own score.** There are three ways, and you pick one. In the browser: "Make your own score…" on the Model page. It shows what your latest run would get before you keep it.

```python
p.add_metric("Cost 5:1", costs={"missed": 5, "false_alarm": 1})  # what mistakes cost, no code
p.add_metric("Mostly within", formula="quantile(abs(actual - predicted), 0.9)")  # a formula, no code
p.add_metric("Money lost", function="money_lost", allow_code=True)  # a function in metrics.py
p.train("lightgbm", metric="Cost 5:1", threshold="best")
```

- *Costs.* Yes or no: `missed`, `false_alarm`, and `found` and `cleared` if right answers cost or earn something. Classes: `{"classes": {"gold": 9}, "pairs": {"gold": {"silver": 2}}}`. Numbers and forecasts: `too_low` and `too_high` for each unit. The score is the average cost of a row.
- *Formula.* It can use `actual` and `predicted`, and `chance` for classes. A formula about single rows is averaged. It cannot use other columns of the table.
- *Python.* Put a `metrics.py` in the project folder. A function gets the real and the predicted values as NumPy arrays and gives one number.

On the command line:

```
ithax-ml metric add "Cost 5:1" --missed 5 --false-alarm 1
ithax-ml train lightgbm --metric "Cost 5:1" --threshold best
ithax-ml metric code     # read metrics.py
ithax-ml metric allow    # then let it run
```

Your own score works wherever a score does: choosing, tuning, comparing, stacks, forecasts, the test rows and exports. Runs from before get it too, without training again. A run keeps the meaning a score had when it was trained, and runs with different meanings are never ranked together.

**Python scores run on your computer.** `metrics.py` can do anything you can do, so it only runs after you allowed that exact file on this computer. A project from someone else, or a changed file, asks again. An assistant has to show you the code first. Registered models, the HTTP service and the stream never run it. An export contains a copy, because it repeats the scores: read it like any program you get.

**Your own code.** Put functions in `steps.py` in the project folder and call them with `{"op": "python", "function": "my_step"}`. A function gets a polars table and must return the same rows in the same order. It is a program, so it only runs after you allowed that exact file on this computer: the browser shows it and asks, or use `ithax-ml code show` and `ithax-ml code allow`, or `p.allow_code()`. You are asked once. A changed file, or a project from someone else, asks again. Runs and models keep a copy of the file, and the copy needs no new yes as long as it is the same.

**Hand it over.** `ithax-ml export 1 --out folder` writes a small Python project that repeats the run without Ithax-ML. With `--score-table new` it also repeats the prediction file byte for byte. That promise holds for the same package versions, operating system and processor type. Elsewhere, scores agree within 1e-9.

## Forecasting

Use this when the question is "what comes next?" and one column holds dates. The Model page does all of it too.

```python
import lowcodeml as lc

p = lc.create("demand", task="forecasting")
p.add("sales.csv", "sales")
p.roles("sales", units="target", day="time", shop="group")  # the group names the series and is optional
p.time_pattern(
    "sales", "units", "day", group="shop", every="week", combine="sum"
)  # trend, season, autocorrelation
p.split("sales", horizon=8, every="week", combine="sum")

a = p.train("ets")
b = p.tune("lightgbm", {"max_depth": [3, 5]})
p.compare(a, b)
p.backtest(a, "Rome")  # what it said for each window, beside what happened
p.final_evaluation(a)
p.forecast(a, "sales")  # the 8 weeks after the last date in the table
```

**Dates and gaps.** The length of a period is found from the dates, or set it with `every`: 1 or 10 seconds, 1, 5, 10, 15 or 30 minutes, hour, day, weekday, week, month, quarter, year, or plain numbers. When several rows share a period, say how to combine them: `combine="sum"` for amounts, `"mean"` or `"last"` for prices and levels. Periods without rows count as unknown. Use `gaps="zero"` when no row means nothing was sold.

**The split** has no random part. The last `horizon` periods are the locked test. Before them, the forecast is tried from several starts, and each time it only knows what lay before that start.

- `folds` is the number of starts. Left out, it is as many as fit, up to 10. The first one has three seasons before it, or two in a short history.
- `step` is the distance between two starts. Left out, it is a little more than the forecast is long, such as 25 for 24 hours. So the starts move through the day, and not all of them are at midnight.
- `delay` says how many periods late your data arrives. With `delay=2`, the two periods just before a forecast count as not yet known, and a new forecast skips the two periods after the last value.
- `level` is the share of values that the range should hold, 0.8 unless you say otherwise. A high share needs many starts or series: 20 together for 0.95.

| Model | What it does |
| --- | --- |
| `baseline` | repeats the last season |
| `last_value` | repeats the last value |
| `season_average` | the average of the last `seasons` (4), such as this hour and weekday over four weeks; `periods` gives another season than that of the split, such as 168 for a week of hours |
| `ets` | exponential smoothing; level, trend and season are chosen per series |
| `arima` | past values and past errors, with a season and with columns known in advance; orders are chosen per series |
| `related` | 2 to 10 series together, each from the past of all of them (VAR) |
| `ridge`, `lightgbm`, `xgboost` | one model for all series, from past values, rolling averages, the same season before, the calendar and other columns |
| `neural_network` | the same table, read by a neural network; for many series or a long history |
| `past_network` | a neural network that reads the past of each series in order and gives all periods at once; for hundreds of series or long ones; needs PyTorch to train |
| `pretrained` | a model that learned from made-up series before it saw yours; good for short histories; nothing is trained; needs one download of 50 MB |
| `custom_network` | a [network that you draw](#draw-a-neural-network), over the same table or over the whole past; needs PyTorch to train |
| `average` | two or three of the others, each with the same share |

**Columns you know in advance.** Say for each other column when its value is known, by the use you give it: `p.roles("sales", promo="ahead", visitors="until_now", size="fixed")`.

- `ahead`: you know it for the periods to forecast, such as a promotion, a price you set or opening hours. `ridge`, the boosted trees, the networks and `arima` use it.
- `until_now`: you only know it afterwards, such as visitors or the weather. The model sees the last known value and how old it is. Only `ridge`, the boosted trees, the networks and, for a single series, `related` use it.
- `fixed`: it never changes for a series, such as the size of a shop. Again only `ridge`, the boosted trees and the networks use it.

To forecast, add rows for the coming periods with these columns filled in and the target left blank. When one is missing, the app names the series and the dates and makes no forecast. `p.forecast(run, "sales", {"promo": 1})` asks what would come with another plan, as `--plan promo=1` does on the command line and "Try another plan" on the Deploy page. A difference between two plans does not prove that the plan is the cause.

Give a column with the measured weather the use `ahead` only if you will have a forecast of it. The scores then look better than they will be in use, because they were made with the weather that really came. The run says so.

**Holidays and events** need no column: `p.split("sales", horizon=14, events={"2024-12-25": "Christmas", "2025-12-25": "Christmas"}, before_events=2)`, or `--events days.txt` with a date and a name in each line. Give a day the same name every year, and list those to come too. `before_events` and `after_events` count the days around them apart.

**ARIMA** finds its orders by itself, or you give them: `params={"orders": "1,1,1,0,1,1"}`, which are past values, differences and past errors, then the same for the season. It learns from the last 5,000 periods of each series, and the run says so when there were more.

- It says what a column does: "Each day with promo raises sales by 110 (99.7 to 121)." The brackets hold the true value in 95 of 100 cases if the model is right. With `log_target=True` it is a percentage.
- A season of more than 24 periods, or two seasons at once, is drawn with waves. A season needs three repeats in the history.
- On newer data the orders stay and the weights are learned again. A history that is shorter than in training uses the saved weights, and a new series gets orders of its own. Both are noted.
- It needs ten known periods for each column, and at most 10% of the periods may be unknown. A series for which that does not hold repeats its last season and is named. With too few periods for every holiday, all listed days share one weight.
- It learns each series alone, which takes about a quarter of a second for each series and start.

**Totals that add up.** Say which columns lie above the series, such as the region of each shop: "Also show totals by" when you set the last periods aside, `p.split("sales", horizon=14, levels=["region"])` or `ithax-ml split sales --levels region`. Each shop is forecast and added up, so the shops of a region always give its total, and the total of all comes along. The range is made for each total from the errors of that total: adding up the ends of the ranges of the shops would make it far too wide, because not all are wrong in the same direction. In a forecast, the column `sales_level` says whether a row is a shop, a region or `all`, so do not add up the whole file. Choose a total under "Series" to see its chart. This works with every model, and only for amounts: averages, prices and rates do not add up. A shop that changed its region is refused.

**Related series.** `p.train("related")` forecasts 2 to 10 series together, such as income, spending and unemployment: each follows from the last values of all. With a single series, up to nine columns of numbers with the use `until_now` take the place of the others. They are forecast along, but not scored. `lags` is the number of past values, 1 to 6, chosen by itself. When most levels drift, it learns from the changes between periods. It needs every value up to the same period, and five known periods for each weight, and it knows no season. That one series helps to forecast another does not prove that it is the cause.

**A neural network** in the place of the trees needs no other step: blanks become 0 with a column that marks them, and columns are scaled, both learned anew at each start. It learns until the error on the latest eighth of the starts no longer falls, so it never stops by what comes later. Its answer is the middle unless you choose another goal. On 100 public hourly series its error was 12% lower than that of LightGBM, and on 200 monthly ones 2% lower; on a single short series, smoothing or ARIMA is the better start. The range comes from the errors at the starts, as for every model. In the network builder, the columns of the forecast stand beside your drawing.

**A network over the whole past.** `p.train("past_network")` does not read a table of past values and averages. It reads the last two or three seasons of a series in order, up to 512 values, together with what is known in advance about each period to forecast, and says all periods at once. On 100 public hourly series its `mase` was 0.73, and on 200 monthly ones 0.92. Learning takes one to three minutes for each start on long data, so the page says how long to expect. It needs at least 200 stretches of the past to learn from; with fewer, use smoothing. `lags` sets how many past values it reads, and `seeds` averages up to 5 networks. Known as TiDE.

**A pretrained model.** `p.train("pretrained")` uses Chronos-3 Synth (tiny), made by Amazon, licence Apache 2.0. It learned from made-up series only, and learns nothing from your data: it reads the past of each series, the columns you know in advance and those you know only afterwards, and answers. In our trials it was clearly better than LightGBM on 3 of 4 sets of series and never clearly worse. The app has its own code for it. With the real weights it gives the same middle as the official package (chronos-forecasting 3.0.0, without its extra passes) in 21 trials on made-up series, to within 0.001% of the spread. The levels farthest out can differ by rounding when the numbers of a series are very large or very small. Its weights are not part of the app. The Model page asks before it downloads them, once for all projects: about 50 MB from huggingface.co. Your data stays on your computer, and afterwards it works without the internet. Elsewhere: `ithax-ml models get`, or `from lowcodeml import pretrained; pretrained.get(yes=True)`. If this computer has no internet, get `model.safetensors` on another one and use "I have the file" or `ithax-ml models add model.safetensors`. The app checks the file against a checksum it holds and refuses any other. An assistant can use the model, but never downloads it. Registered versions and exports take a copy of the weights and the licence along. It gives the middle or a level (`objective="quantile"`), not the average, and at most 1,024 periods. There is nothing to tune, and no importance to show. 100 series take about 3 seconds per start. `lags` sets how many past values it reads: 2,048 unless you say otherwise. `ithax-ml models remove` deletes the download.

To change it, open the network builder and begin with "Whole past", "Straight lines" or "Trend and rest". The block "Readings over time" gives the past or the periods ahead, "A line per period ahead" gives each period numbers of its own, "Cut into lines" makes pieces such as weeks, and "Average of neighbours" finds the trend. A drawing that reads the whole past only works in a forecasting project.

**An average** is often steadier than one model: `p.train("average", params={"models": ["ets", "arima"]})`. Settings of a member have its name in front, such as `arima.orders`. A member that is worse than the simple guess is left out and named. The range and the verdict come from the errors of the average itself. `p.tune(stack=True)` also tries the average of the best kinds.

**A day and a week.** With hours, both seasons count when the history before the first start holds two weeks: `season="24, 168"`, found by itself. Minutes follow the hour and the day (`"60, 1440"`), seconds the minute and the hour. A season can hold up to 10,080 periods, a week of minutes. `time_pattern` then shows the usual day and the usual week. `ets` keeps only the first season and says so.

**Things that rarely sell.** When more than half of the values are 0, a forecast of 0 wins by `mae`, `wape`, `mase` and `smape`. The split and the run say so. Choose by `rmse`, or give your costs. Each run also compares the sum of its forecasts with what really came, and a promotion checks that the first is neither under half nor over twice the second.

**The simple guess.** Every model is compared with the best of a few guesses that need no model: the last value, the last season, and the average of the last four seasons. With hours, both the day and the week count as a season. The same guess is used on the test rows and before a promotion.

**Better, or chance?** The result says for example: "Tried from 10 starts between 2024-05-03 and 2024-08-20. By MAE: better, but this can be chance." Starts that lie within one forecast length count as one, because they saw nearly the same values. With fewer than five separate starts there is no verdict, and the split says so before you train. When one start makes up more than a quarter of the whole error, the result names its day.

**Read the scores.** `mase` below 1 means the forecast is off by less than the usual change from one season to the next. `wape` is the total error as a share of the total. The shaded range is made to hold the real value 8 times in 10; its width comes from the errors in the validation windows. It is called wrong only when chance does not explain the difference.

- `time_pattern` calls something a season only when it repeats more than chance alone would. Averages per month of three years of noise also differ.
- `time_pattern` averages the rows of one period, which suits prices, levels and positions. Use `combine="sum"` for amounts.
- Data can come in bursts, such as games on some days. When fewer than half of the periods have rows, `time_pattern` takes a longer period and says so. If you set `every` yourself, it shows the values but no trend or season, because those would only describe the gaps.
- A short history, or one series that stops before the others, gives a note with the forecast.
- When swings grow with the level, train with `log_target=True`.
- A column with no use, or with the use `feature`, is left out, and the run names it.
- Table steps also apply to a new history, so a formula may use the target here.

**Corrections by hand.** You may know what the model cannot: a trade fair, a strike, a large order. On Deploy, make the forecast and choose "Correct by hand" below it. The forecast is kept as it is, and your numbers stand beside it, each with a reason and a name. Once the periods are over, "Compare with what happened" reads the new table and says, for example: "Your 14 corrections lowered the error from 12% to 9%. 10 came closer to what happened, and 4 ended further away." It also says when this can still be chance: that is a sign test, how often a coin would be as uneven. With several people or reasons, it shows each of them. The error is the total error as a share of the total (`wape`) over the corrected periods. Models never learn from corrections, and locked test rows stay out until the final evaluation.

```python
kept = p.keep_forecast(run, "sales")
p.correct_forecast(
    kept, [{"time": "2024-05-01", "series": "Oslo", "value": 120, "reason": "a fair"}], by="Ann"
)
p.write_forecast(kept, "plan.csv")  # or fill in your_number and reason with Excel,
p.correct_forecast(kept, "plan.csv", by="Ann")  # and take it over
p.compare_forecast(kept, "sales_until_june")["result"]["words"]
```

On the command line: `ithax-ml corrections keep sales --run 3`, then `set`, `write`, `read`, `compare` and `list`.

**In use.** Give the model a history and it forecasts what follows: `ithax-ml score --model demand@production --in sales.csv --out next.csv`. Over HTTP, the rows you send are that history. `ithax-ml drift` works differently for a forecaster: it forecasts the last periods of the new rows from the rows before them, and compares the error with validation. Streams, reasons per row and output contracts do not apply.

On the command line: `ithax-ml pattern sales units day --group shop`, `ithax-ml split sales --horizon 8 --every week --combine sum`, `ithax-ml train ets` and `ithax-ml backtest 1 --series Rome`.

## Time until something happens

Use this when the question is "how long until?": until a customer leaves, a machine fails or a disease gets worse. For some rows it has not happened yet. They still count, until the end of the time they were watched. Two columns say this: the **time** each row was watched, and the **event**, whether it had happened by then.

**Dates instead of a time.** Give the day it started and the day it happened, which is blank where it has not happened yet. Also say until when you know about the others: one day for all, such as the day the data was taken, or a column with the day each was last seen. The app then makes both columns:

```python
p.watched("customers", "joined", "left", "2025-01-01")  # days_watched and has_left
p.watched("visits", "first", "relapse", "last_visit", unit="months")
```

Without the last answer it only tells you what it would make, and proposes the latest date in the table. The two columns are cleaning steps, so you can undo them, and the days themselves are then no inputs, because they give the answer away. When you add a newer file, the app asks for the new day first. In the app, choose "My table has dates instead" in "Choose what to predict".

**Rows that are older than your records.** Your records begin in 2020, but some machines were built in 2005. Those that failed before 2020 are in no file, so the old ones that you see are the strong ones, and a plain curve looks too good. Say when the records begin, with `entry="2020-01-01"` in `watched`. Each row then counts only from the age it had on that day. With a column of your own, use `survival_curves(..., entry="age_at_start")`. When very few rows are watched at the beginning, the app says so, and `after=2` begins the curves later. If every row was watched from its start, say `from_start=True`. Until you answer, the question stands under each curve, at the test rows and in each run. This works for curves and for the factors, not yet for training a model.

**Something else can end it.** After a death there is no relapse any more, and after a transfer no discharge. When the event column has three or more values, the app asks what each one means: it happened, something else ended it, or still going. Then there is one line per outcome and one for "nothing yet", which add up to 100%. Counting such rows as "not yet" would make the outcome look more common than it is.

```python
p.survival_curves("patients", "days", "end", happened="relapse", ended_by="died")  # remembered for the table
```

A hazard ratio then says how fast it happens among those still going, not how many get it in the end. When other outcomes end more than 5% of the rows, most models say who comes first but give no chances. Trees that let effects change (`step_trees`) learn every outcome, so they give both. Rows that came into view later cannot be combined with this yet.

**How much longer, on average?** With groups, the answer also says how much longer it takes in one group, up to a moment that all groups reach (choose another with `upto=24`). When the effect changes over time, this comes first, because one hazard ratio does not describe it. With three to ten groups, every pair is compared, and p is adjusted for the number of pairs.

**A smooth curve.** `p.survival_curves("pumps", "hours", "failed", smooth="best")` lays a smooth curve over the steps: Weibull or log-normal, whichever fits better. It says when 10% have failed, and with Weibull if failures become more frequent with age (a shape above 1) or are early faults that die out (below 1). Two pictures show if it fits: the curve over the steps, and points that should lie on a straight line. Where it leaves the range of the steps, the answer warns you not to read figures from it. With a smooth curve, `at` may lie beyond the time watched, up to ten times as far. There the line is dashed and is a guess: the answer says what the other of the two curves gives, and they can lie far apart. Each group gets a curve of its own. On the page: "With a smooth curve" under Options. On the command line: `--smooth`.

**A table for a paper.** `p.survival_table("patients", "days", "worse", "arm", moments=[365, 730], adjust=["age", "stage"])` makes one row per group: rows, events, how long they were watched, the time by which half had it, the share by up to three moments, and hazard ratios against the first group, alone and with the columns of `adjust` held equal. All have 95% ranges, and each figure is the one that the other two questions give. On Explore it is "How long, as a table for a paper?", and "Add to report" keeps it. `ithax-ml survival patients days worse --by arm --table --moments 365,730 --factors age,stage` prints it to paste.

**Who left before the end?** A curve is only right when those who were lost are like those who stayed. The app compares the groups and tells you when one lost more rows than the others. It cannot see whether the ones at high risk leave. If rows are only seen at visits, say how many days lie between two of them, such as `visits=90`. A row then counts as lost only when a whole visit is missing.

```python
import lowcodeml as lc

p = lc.create("trial", task="survival")
p.add("patients.csv", "patients")
p.survival_curves("patients", "days", "worse", group="arm")  # no model needed

p.roles("patients", days="target", worse="event", patient="id")
p.split("patients", positive="yes")  # the value of `worse` that means it happened
a = p.train("cox", at=365, within="study")
b = p.train("lightgbm", at=365, within="study")
p.compare(a, b)
p.final_evaluation(a)
p.predict(a, "new.csv", "risk.csv", output="both")
```

In the app, choose "Predict how long until something happens" as the purpose, then the two columns in "Choose what to predict".

- **`at`** is the time that chances are about, such as "within 365 days". Without it, the app takes the time by which it had happened in half of the cases.
- **`within`** compares only rows that share a value, such as patients of one study. The score is then worked out per study and averaged.

| Model | What it does |
| --- | --- |
| `baseline` | gives every row the same curve; always scored next to the others |
| `cox` | says how much each column speeds it up. A good first model |
| `lightgbm`, `xgboost` | trees that learn from the same likelihood, for curved patterns |
| `step_trees` | trees whose effects may change over time, for parts that fail early beside parts that wear out. Slower |
| `stack` | combines them |

**When effects change over time.** The other models give every row the same curve, moved up or down, so no row can start safer than another and end worse. `p.train("step_trees", at=365)` cuts the time into 12 steps (`steps`, 5 to 40) and learns the chance of each step. Its chances are corrected on training rows that it had not seen. On made-up data with 2,000 rows, its Brier score was about 0.013 better than that of Cox regression where effects turned around, and 0.003 worse where they stayed the same. So compare it by the Brier score, and with fewer than 100 events use Cox regression. It has no hazard ratios, because there is no single one. Its risk, and the reasons for a row, are about what gathers until `at`.

**Read the scores.** The concordance is the share of pairs of rows where the model names the one where it happens first: 0.5 is guessing, 1 is perfect. It says nothing about the chances. For those, see the Brier score, which must be below that of one curve for all, and the charts of what was said beside what happened.

**Predictions** are a risk (2 is twice as often as for the average row), the chance that it has happened by `at`, and the time by which it is more likely than not. That time is blank when the chance stays below one half.

**Rows that are already under way.** For machines that have been running for some years, ask for the chance from now on. Name the column with how long each one has been there, and how far to look ahead:

```python
p.predict(
    a, "machines_now.csv", "next.csv", since="age", ahead=2
)  # the chance to fail within the next 2 years
```

The answer is in the unit of the time column. Give the other columns as they were at the start of each row, not as they are today. The answer is blank for a row where that goes beyond the longest time in the training rows. In the app, answer "Have the new rows already been running for a while?" on the Deploy page. An exported model, the HTTP service and a stream take `--since age --ahead 2`.

- A column that is only known later, such as the number of visits, gives the answer away. The app asks about columns that go with the outcome too well.
- When something else can make the event impossible, such as death before a relapse, say so (`ended_by`). Otherwise the chances come out too high.
- A hazard ratio is an average over time. When the check says that an effect changes, look at the curves.
- Not here: columns that change over time, and random survival forests.

On the command line: `ithax-ml survival patients days worse --by arm`, `ithax-ml survival patients days end --happened relapse --ended-by died`, `ithax-ml survival patients days worse --by arm --upto 24`, `ithax-ml survival patients days worse --factors age,arm`, `ithax-ml watched customers --start joined --end left --until 2025-01-01`, `ithax-ml score --run 1 --in now.csv --out next.csv --since age --ahead 2`, `ithax-ml split patients --positive yes` and `ithax-ml train cox --at 365 --within study`.

## MLOps engineer

```
ithax-ml evaluate 1 --by you
ithax-ml model register 1 survival --meant-for "teaching" --not-meant-for "decisions about people" --contact "Ada"
ithax-ml model check survival@1
ithax-ml model promote survival@1 --by you --reason "first release"
```

`check` shows what must hold: files intact, one final evaluation on untouched rows, no input that may give the answer away, better than the average in validation and, by more than chance, on the test rows, and not worse than production. A failed check stops the promotion. `--waive` promotes anyway and writes that in the audit log. `ithax-ml model rollback survival --by you --reason "..."` returns to the version before. Rolling back again goes one version further; on the first version the command ends with code 4.

A name stands for one question: a run that predicts something else needs a new name.

**Groups and unusual rows as a model.** Register, promote, score, serve, stream, export and check drift with the same commands. There is no test score, so the gates differ: stable when learned from other rows, with every group coming back by at least 60%, clearer than in shuffled data and than in one cloud without groups (groups), and a warning that a new version gives the group numbers or scores a new meaning. The output has the group with `group_probability` or `group_distance`, or `unusual` with `unusual_score`. The limit stays the one that was learned, so more flagged rows than before is itself a signal.

**What is running goes along with production.** `serve` and `stream` started with `--model survival` or `--model survival@production` change to the new version within seconds after a promotion or a roll back. No answer is lost: the old version answers until the new one is opened and checked. When it cannot be opened, the old one goes on, the service says so in its window, and `/health` has `could_not_open_version`. Started with `--model survival@3` or a packaged file, they never change. Every answer names its version. Because a promotion reaches everybody who sends rows, `check` also says when the new version needs a column that the live one does not. `ithax-ml model rollback survival --from 3` does nothing when version 3 is not in production any more.

**Move a model.** `ithax-ml model package survival@production --out survival.lcml` writes one file. On the other machine, `ithax-ml model verify survival.lcml` checks every checksum and 20 rows with known answers. Models are JSON or booster text, never pickle. LightGBM models are also checked line by line before LightGBM reads them. Still, open models only from people you trust: XGBoost models do not get that check. A model with its own `steps.py` runs only with `--allow-code`.

**Score in batch.**

```
ithax-ml score --model survival@production --in new.csv --out scored.csv --run-key 2026-12-24
```

A file with title rows needs the same options as the import: `--header-row`, `--sheet`, `--separator`, `--encoding` or `--sql`. The output appears complete or not at all. `--with-ids` puts columns that name the rows, such as `customer_id`, in front; the workbench always does. A note says when the model has learned from these very rows, and when a column is blank that never was in training: the answer there is a guess. Repeating the same `--run-key` does no work twice. One value that does not fit its type refuses the file. With `--rejects rejected.csv` such rows go there with their number and the reason, and the others are scored. `--reasons 3` adds the three columns that pushed each prediction most, such as `calls = 5 (+0.42)`, or for unusual rows the columns that stand out, such as `calls = 90 (usual: 2)`. A `.manifest.json` file next to the output records the model and the checksums.

**Fixes of the new table.** A table of the project is predicted as the Data page shows it, with its own fixes. That holds for scoring, forecasts, reasons, drift, comparing versions and what really happened. The answer says when own fixes counted.

- A fix that the model makes itself is made once, even when the new table has it too.
- Rows that a filter of the new table leaves out get no answer, and you are told how many. A filter that the training table had as well leaves out nothing: each new row gets an answer.
- Sometimes a fix of the new table depends on one that the model makes itself, or a copy already holds fixes that would change it again. Then nothing is predicted, and the message names the fixes.
- A file is always read as it is.

**A column with another name.** When the new rows have `Income` and the model needs `income`, Deploy shows the column that may be the same one, and says whether its values look like those in training. "Yes, use it as income" is one press, and "Change" takes it back. Nothing is matched without your answer, and a column with values that cannot fit is refused. The answer is kept with the version of the model, for files with the same columns. Elsewhere, name it: `ithax-ml score ... --rename Income=income`, the same with `drift`, or `p.predict(run, "new.csv", "out.csv", rename={"Income": "income"})`. Over HTTP and in streams, send the names that the model learned.

**Serve over HTTP.**

```
ithax-ml serve --model survival.lcml --port 8080
curl -X POST localhost:8080/v1/predict -H "content-type: application/json" \
  -d '{"rows": [{"Pclass": "1", "Sex": "female", "Age": 30, "SibSp": 0, "Parch": 0, "Fare": 80, "Embarked": "C", "PassengerId": 1}]}'
```

`/v1/explain` takes the same rows and returns the push of every column, up to 1,000 rows at a time. Add `"outcome": "gold"` to choose a class. A model for unusual rows returns its reasons here; groups have none, because their profile is the explanation. A linear model registered before explanations existed must be registered again.

**One bad row.** Without more, one row that cannot be scored refuses the request, and the errors name each row and column. Send `"on_error": "skip"` with the rows, and the good ones get their answers: `rows` says which row each prediction belongs to, and `errors` what was wrong with the others. With `"strict": true`, rows with unknown columns, labels the model never met or numbers far outside the training rows count as bad too.

**A description for programs.** `/openapi.json` lists every column with its type and whether it was ever blank, the shape of the answers and errors, and made-up rows that can be sent as they are. Tools such as openapi-python-client make a client from it. `ithax-ml model describe survival@3` prints the same without a service.

There are also `/v1/schema`, `/health` and `/metrics` (Prometheus text). To listen beyond your own computer, set `ITHAX_ML_API_KEY`. `ithax-ml model dockerfile --model churn.lcml` prints a Dockerfile that installs what this model needs, such as XGBoost.

**Check drift.** `ithax-ml drift --model survival --in new.csv` compares new rows with the training rows. It needs 1,000 rows, because smaller samples give false alarms. Change that with `--min-rows`. With fewer rows there is no verdict, and the command still ends with code 0. `--model survival.lcml` checks with a packaged model, without its project.

**Watch a model in use.** Add `--watch` to `serve`, `stream` or `score`. The model then keeps a record in its project, and Deploy shows it on the tab Watch:

```
ithax-ml serve --model survival@production --watch
ithax-ml live --model survival@production --outcomes what_happened.csv
```

- *Drift.* Each day, week or month with 1,000 rows is compared with the training rows: the answers and every column.
- *Ranges.* The web service, the stream and the record always hold the range of a predicted number. Once outcomes are known, you see how many lay inside, beside how many were promised.
- *Accuracy.* Add what really happened when you know it: a table with the id of each row and the outcome, on Deploy, with `--outcomes`, or over HTTP as `{"outcomes": [{"id": 1, "actual": 1}]}` to `/v1/outcomes`. From 30 outcomes in a period you see the score with the range that chance allows, next to validation. One period clearly worse is a warning, two in a row are an alert.
- *Outcomes that arrive late.* The first outcomes are often not like the rest: a customer who leaves is known at once, one who stays only later. So there is no verdict until 95% of the outcomes of a period are known, unless the missing ones cannot change it. Until then the page says how many are known, and the chart draws a ring. Under "How do outcomes arrive?" you can say that only rows picked at random are checked (then 30 are enough), or only some rows (then there is a score but no verdict). On the command line: `ithax-ml live --model survival --arrive random`.
- *Silence.* Often nobody reports that nothing happened. When some outcomes came and nothing more for 30 days, the page asks once whether it did not happen for the others or whether you do not know. `--silence no --after 30` says it on the command line.
- *Time until something happens.* A model of the time until something happens is not scored row by row, because the rows where it happened first are known first. Instead, the page sets what the model said beside what happened, for all rows and in three groups by risk: "Said 37%, happened 37% (36% to 38%) by 365 days." Add a table with the id, how long it took and what happened; rows where nothing happened yet can be left out. Then say until which day this table is complete, with "Complete until" or `ithax-ml live --model leavers --outcomes gone.csv --complete-until 2025-01-31`. Rows without news count as still going until that day. Set it too late, when events of the last weeks have not been reported yet, and a good model looks wrong. A verdict needs that day and 50 rows where it happened. With outcomes for only some rows there is none. Over HTTP, send the time as `after`: `{"id": 1, "actual": "yes", "after": 12.5}`. For rows that were already under way, the time counts from their start, as in training. A model that only ranks rows gives no chances, so this is not possible for it.
- *Alerts.* The menu shows "Deploy (1 alert)", and so does the list of projects. For a message, run `ithax-ml live --model survival@production --on-alert "python tell.py"` every night. It starts your command with the verdict as JSON on its standard input, once per alert. An alert is told again only after it was over. A command that fails is started again the next time. With `--quiet-days 2` you also hear when nobody has asked the model for two days. The app itself sends nothing.
- *No id column?* Each answer of the service and the stream comes with a prediction id. Send it back with the outcome, and name the columns with `--key` and `--actual`. A scored file needs an id column.
- *Forecasts.* Add the history again once it holds the new periods. Each forecast is compared with what happened. There is no drift.
- *After a change of version.* Each version has its own record, also when a running service changed. Outcomes sent to the service count for the version that gave the answer. With `--watch use/`, each further version writes to a folder inside, such as `use/0004`.
- *Another computer.* A packaged model writes to a folder: `--watch use/`. Bring it in with `ithax-ml live --model survival@1 --collect use/`. Doing it twice does no harm.

The record holds counts, the answers, the outcomes and checksums of ids, not the values of new rows. "Free up disk space" can delete it. `ithax-ml live` ends with code 5 on an alert.

**Is a new version better than the live one?** Two scores from different rows cannot say it, and neither can a tiny gap on the same rows. So both versions answer the same rows, and the difference comes with its 95% range:

```
ithax-ml model compare survival@3
ithax-ml model compare survival@3 survival@production --in march.csv
```

It answers "clearly better", "clearly worse", "no clear difference" or "not known", such as "survival@3 is clearly better than survival@production: log loss lower by 0.021, between 0.008 and 0.034, on 1,800 rows". Without `--in` the locked test rows of the new version are opened for both, which the log records. With `--in`, give rows with their outcome. Rows that one of the versions learned from are left out and counted, by the id or by a date. Without an id or a date nobody can tell, and the answer is "not known". So is it with fewer than 30 rows. The check "not worse than production" before a promotion uses the same comparison. On Deploy, choose "Compare" beside the version; in Python, `p.compare_versions("survival@3")`.

**Train again with collected outcomes.** Once the record of use knows what happened to many rows, the live model can learn from them. The record keeps no values, so give the table or file with the rows that were asked about:

```
ithax-ml model renew survival --rows march.csv
```

The outcomes find their rows by the id. The new rows go under those that the live version learned from, in a table of their own, and rows that it knows already are not added twice. New test rows are set aside, a run with the same settings follows, and it becomes the next version. It does not go live. If the outcome is known mostly for rows where the model said yes, a warning says so: such a sample was picked by the model. This needs an id column, and it is for models that predict a class or a number. A network that you drew needs PyTorch here, as in its first training. On Deploy, this is under Watch; in Python, `p.renew("survival", "march.csv")`.

**All of it every month.** Put these lines into a file, `monthly.sh` on Linux or a Mac, `monthly.cmd` on Windows:

```
ithax-ml score -p shop --model survival --in new.csv --out predictions.csv --watch
ithax-ml live -p shop --model survival --outcomes outcomes.csv
ithax-ml drift -p shop --model survival --in new.csv
ithax-ml model renew -p shop survival --rows new.csv --compare
```

Give full paths, also for `ithax-ml` itself, because a schedule starts in another folder. On Linux, `crontab -e` and the line `0 2 1 * * sh /path/monthly.sh` start it on the first of each month at two. On Windows: `schtasks /Create /TN monthly /SC MONTHLY /D 1 /ST 02:00 /TR C:\path\monthly.cmd`. The last line opens the test rows that were just set aside, and ends with code 4 when the new version is clearly worse or nothing can be said. Whether it goes live is decided by a person.

**Follow a stream.** `ithax-ml stream` ends with its totals. `unseen_values` counts, per column, the labels that the model never saw in training, and blanks where training had none: a rising number means that the source changed. The HTTP service counts the same under `/metrics`.

**Rows unlike the training rows.** The model still answers, and a note tells you how many there are, in every way of scoring:

- A label the model never saw, or a blank where training had none, counts as the average row. Tree models give what their trees say.
- A number far outside the training rows is named: "income: 1 value is far outside the training rows (7000, they reached 160)". Far means more than half the width of the training values beyond them. A tree answers as for its highest value; a network or a line goes on, so its answer can run away. Versions registered before the app kept these limits say that it is not known.
- A predicted number too large to write stays blank. This happens with a logarithm of the target and inputs far from the training rows. An answer more than 10 times the largest value in training is kept, but look at its inputs first.

**The model card** says what a version is for and not for, whom to ask, its scores and its known limits. `ithax-ml model card survival@1` shows it, and with `--meant-for`, `--not-meant-for` or `--contact` it is completed later; on the Deploy page, choose "Read" beside the version. An empty answer is a failed check before production, which `--waive` can set aside. The next version starts with the answers of the last one.

**Trace a prediction file.** `ithax-ml lineage scored.csv` goes back to the model, the approval, the split and the training file. The same with `p.lineage("scored.csv")`, or on the Deploy page under "Where does a prediction file come from?".

| Exit code | Meaning |
| --- | --- |
| 0 | done |
| 1 | unexpected problem |
| 2 | wrong usage |
| 3 | the data does not fit |
| 4 | a gate failed |
| 5 | drift alert |
| 6 | a model file was damaged or changed, or needs `--allow-code` |
| 7 | out of memory, or stopped before the memory was full |
| 8 | project busy or changed, try again |

**Too large for the memory.** Work on the command line stops at the same limit as a job in the app: three quarters of the computer's memory, with all its processes together. It says so, ends with code 7 and never leaves half a run or table. Trials that a tuning finished are kept, and the message shows the best one. Use fewer columns or rows. There is no such limit in Python, where the work is part of your own program, nor for `ui`, `mcp`, `serve` and `stream`, which keep running; jobs started from `ui` and `mcp` have it.

## Combine tables

For anyone with more than one file. Open Data and then "Combine tables".

| You want | Choose | Example |
| --- | --- | --- |
| more facts about the same people or things | Add columns from other tables | results next to players |
| more rows of the same kind | Put tables under each other | a file per year |

1. Choose the table to start from. Its rows are the rows of the result.
2. Tick the tables to add. Each one appears as a box on the diagram, with a line to the table it belongs to. Tables of one kind, such as a table per year, share a box, because they are put under each other first.
3. Check the suggested lines. If you choose other columns and far fewer rows match, the page offers the suggested ones again. Columns are suggested if their names say the same (`nfl_id` and `nflId`, or `customer_id` and the `id` of customers) and their values occur in both tables. Prices and other decimals are never suggested, because they can be equal by chance.
4. Click a box to see how many rows match, examples of those that do not, and what the table adds.
5. Under "Try it on a sample", choose rows that you know. See below.
6. Save. This always makes a new table with all rows; your other tables stay as they are. The new table remembers its sources. When one of them changes, it shows "Update this table".

**The diagram.** Drag from a column to the one that holds the same thing in another table. Or click one and then the other, which also works with Tab and Enter. The × takes a line away. A table can be linked to an added one: games have no player number, but plays do, so games hang on the plays and pass their week on to the players. A second line between the same two tables means that both must match. A table without a line is left out, and the page says so. In step 3 you can do the same with lists instead of lines.

**Try it on a sample.** The preview shows the first rows, random rows, or rows with certain values, such as `Ann` and `Bo` in `name`. Choose 100 to 10,000 rows. Averages and totals in the preview use all rows that belong to them, so they are the ones that will be saved. With "Keep them all", a sample shows several matches of each row. In Python:

```python
p.combine("players", "tracking_2024", sample={"rows": 500, "how": "random"})
p.combine("players", "tracking_2024", sample={"column": "name", "values": ["Ann", "Bo"]})
```

On the command line: `--rows 500 --random` or `--where name=Ann,Bo`.

**Several rows for one match.** One player has thousands of tracking rows. Standard is to summarize them to one row per player: averages of numbers, and how many different games or plays. Tick other summaries on the page. A total or a number of rows that comes from a table further away is added up again, so the total of the order lines arrives as the total of the customer. Averages and most common values are not summarized a second time, because an average of averages is not the average of all lines. The page names what is left out and the way to get it: combine the order lines with the orders first, starting from the lines, then add that table to the customers. "Keep them all" repeats the row of the first table for each match. Totals of its columns are then too high, and the page warns you.

**Rows from later.** When the first table has a date and a summary counts rows dated after it, the page says so. A model that has to answer on that date cannot know them. Then choose "A summary of the time before" and the two dates (`known_by` and `dated`), and only earlier rows count.

**Rows without a match** stay in with blanks, or are left out if you say so. Rows that exist only in the other table are never added. Below the picture of what matches, "Rows of sales without a match…" shows them, from either table, and keeps them as a table of their own, so that you can look first and repair then. In Python: `p.unmatched("sales", "customers", on="customer", save="left_over")`, or `side="other"` for the other table.

**Nearly the same names.** `Acme Ltd.` finds no `Acme Ltd`. "Look for nearly the same names…" lists the names without a match, each beside the one of the other table that differs only in capitals, accents, punctuation or the order of words, or by a typing error. Nothing is ticked before, because two names that are one letter apart can be two companies. When two names are as close, both are shown and neither is proposed, and the others can be paired by hand. The pairs belong to the combination, and your tables stay as they are. Ids and codes are refused: SKU-105 and SKU-106 are one change apart and two products. Test rows that are set aside are not read for this. In Python and on the command line:

```python
p.suggest_names("sales", "customers", on="customer")
p.combine("sales", "customers", on="customer", same={"Acme Ltd.": "Acme Ltd"}, save="sales_by_city")
```

`ithax-ml combine sales customers --suggest-names` prints the pairs, `--same "Acme Ltd.=Acme Ltd"` uses one, and `--unmatched first --save left_over` keeps the rows without a match.

**The same match next time.** Saving a combination remembers how its tables were matched: the columns, the settings of time, and which table had one row per match. The next combination of these tables starts with that, and so does "Query with SQL" when you add one of them. When you replace a table that had one row for each value, and the new file has several, the app says so: "lab had one row per sku. Now 3 have more". Look at those rows before you update what is made from the table. Python, the command line and assistants say the same.

**Tables under each other, with other names.** Exports rename their columns. When `jan` has `Qty` and `feb` has `Quantity`, the page asks "Are they the same?", and one click makes them one column. Pairs that it does not see can be chosen under "Columns that are not in every table". When `amount` is a number in one table and text in another, such as `3,5` and `unknown`, choose "Read as numbers" or "Keep as text". A text that is no number becomes a blank, and the page counts them. In Python: `p.stack(["jan", "feb"], rename={"feb": {"Quantity": "Qty"}}, read={"amount": "number"}, save="year")`. On the command line: `ithax-ml combine jan feb --stack --rename feb.Quantity=Qty --read amount=number`.

**Values written differently.** A number and a text are compared as numbers, so 7 and 007 are the same. For names, tick "Ignore capitals and spaces".

On the command line, `--on nfl_id` or `--on nfl_id=player` sets the match, `--measure s=average,highest` the summaries, `--every-row` keeps all rows, and `--matching` leaves out rows without a match. Without `--save` you only see the result.

Several kinds of tables work there too: `ithax-ml combine players plays games` finds a link for each. To set each link yourself, use Python:

```python
p.combine(
    "players",
    [],
    save="wide",
    links=[
        {"tables": ["plays"], "on": [["nfl_id", "nfl_id"]], "repeats": "summary"},
        {"tables": ["games"], "to": "plays", "on": [["game_id", "game_id"]]},
    ],
)
```

The query behind it is under "For experts: the SQL behind this". Use it as a start for your own.

### Columns to rows, and back

A file with `visit_1` to `visit_40` cannot be charted or tested by visit. On "Combine tables", choose "Turn columns into rows, or back". One table is enough.

1. Choose the table. Columns that differ only in a number are found and listed together.
2. Tick those that belong in rows and name the number, such as `visit`. The page shows the size and five rows before and after.
3. Save. The new table remembers how it was made, so "Update this table" makes it again when the first one changes.

Blanks stay as rows, unless you tick "Leave out rows where all of them are blank". The column that names the person gets the use Group, so a split never divides a person. A table without such a column gets `source_row`. Rows set aside as test rows in the first table do not come along.

"Make one column per value" is the way back: choose the column that gives the names, what fills the new columns and what one row is about. When several values fall into one place, choose the first, average, total, lowest or highest. Columns that change within one new row are left out, and the page names them. 200 new columns are allowed, up to 1,000 if you say so. Above 50 million rows the app refuses.

```python
p.reshape("study")  # lists the numbered columns
p.reshape("study", save="visits", families=["weight", "pain"], counter="visit")
p.reshape(
    "visits", save="study_again", way="columns", row=["patient_id"], names="visit", values=["weight", "pain"]
)
```

```
ithax-ml reshape study weight pain --counter visit --save visits
ithax-ml reshape visits --names visit --values weight,pain --row patient_id --save study_again
```

Columns with other names: `families={"weight": ["first_kg", "last_kg"]}`, or `weight=first_kg,last_kg` on the command line. They are counted in that order.
### Match by time
A machine logs its speed every second, and the laboratory measures one sample of a product now and then. A patient has a visit every week and a blood test every few months. Both tables name the product or the patient, but not at the same moments. Link them by that ID, and the page asks which rows of the other table count:
| Your data | Choose | Looks ahead |
| --- | --- | --- |
| a result stays true until the next one: laboratory values, prices, a stage, a setting | The last one known by then | no |
| the other table is recorded much more often: a log per second beside one result per hour | A summary of the time before | no |
| two records of the same moment whose clocks differ a little, or visits planned for a certain day | The nearest in time | yes |
| the other table has a start and an end: batches, shifts, treatments | The period around the row | if the values were only known at the end |
The app suggests one of the first two if both tables have dates and several rows for an ID. If each product has one result that came in the middle of its log, the app suggests the first, so the time before it stays blank. If you keep the result on all rows, the app says how many got it too early. It does not matter if the records are seconds, weeks or uneven times apart.
- **Values never come from another ID.** A product without a sample stays blank, and so does the time before its first result. The page counts both, and draws them. It also says how many rows of the other table are not used because they came too late, and the saved table keeps that sentence.
- **When.** Choose the date on which the result was there, not the one on which the sample was taken. If only the time of the sample is known, type how much later the result came under "More about the time". For days without a time, the same day is the same moment: they count from the next day, unless you tick "The same day counts too".
- **How old a value may be.** Without a limit, a result from last year still counts. The page says how far apart results usually are and suggests a limit. Columns that change at different speeds can have limits of their own. "Add a column with its age" shows a model, and you, how old each value is.
- **Only the time in common.** Tick "They only share the time" if the other table has no ID, such as the weather or one sensor for the whole hall.
p.combine("log", "lab", repeats="latest", back="8 hours", save="log_with_lab")
p.combine("log", "lab", dated="sampled_at", delay="2 hours", back_of={"ph": "1 hour"})
p.combine("lab", "log", repeats="summary", known_by="sampled_at", back="1 hour")
p.combine("lab", "log", known_by="sampled_at", rows_back=20)
p.combine("log", "weather", on=[], repeats="latest")
On the command line: `ithax-ml combine log lab --in-time latest --back "8 hours"`. The other choices are `nearest`, `period --until ended_at` and `before`, and `--time-only` leaves the ID out.
**Summaries of the time before.** Each row gets a figure over the rows of the other table that came before it, not at the same moment: number of rows, average, total, lowest, highest, median, spread, how many different, most common, and `last`, the most recent value. A row with a date and nothing before it gets the number 0 and a blank average. A row without a date gets blanks, because nobody can say what was known then. The page says how many rows of the other table count for no row at all.

```
p.combine("patients", "visits", repeats="summary", known_by="admitted", dated="visited", back="90 days",
          measures={"lab": ["average", "last"]}, save="ready")
```

All of these take seconds for a million rows and a million visits, except the most common value. That one compares pairs of rows, and is refused above 100 million of them.

**The last rows side by side.** An average hides the order: a temperature that climbs and one that falls can have the same one. Under "A summary of the time before", tick "The last ones" for a column and say how many. Each row then gets `speed_back_1` for the last one before it, `speed_back_2` for the one before that, and so on, up to 100, with columns that say how long ago each one was. A row with fewer of them gets blanks. Rows from later never count. Every model can use these columns, and a drawn network can read them in order with the block "Readings over time". In Python: `rows_back=20`, on the command line `--in-time before --rows-back 20`. The measure is called `rows_back`, while `last` gives only the most recent value.

**Fill blanks from the other table.** If both tables have the column, tick it under "Fill their blanks, and add no second column". Only blanks get a value, from the same ID. A value that is there is never changed, and the page says how many differ. In Python: `fill=["sex", "birth_year"]`. If the value is in another row of the same table, fill it there with the cleaning step "Fill blanks from other rows". An average over all patients or products is a guess about somebody else, so use it last.
**If a model learns from the result:**
- **To predict from laboratory values**, start from the log and take the last result known by then. At the moment of a prediction, the model has the same.
- **The answer itself never comes from the same moment.** A value of the same moment may be used, because a measurement is often entered together with the row. But if the other table also holds the target of your first table, or a column made from it, only another moment counts for that column. Where dates have no time of day, a day is one moment. The page says so. That also holds for what a typed query computes from the target, such as `round(y / 10)`. A column from another file that is almost the target (a likeness of 0.95 or more) is named, and you decide whether to keep it. If a query, a fix or a copy chose its rows by the target, such as `WHERE y > 55`, no row of the same moment counts at all, and neither the age nor the number of rows is added, because they can tell the answer too, also from a row of another moment. The columns are still added, but whether one is blank can tell the answer as well. So the page warns you, and training names them until you give them the use Not used or say that they are known by then. That also holds if the rows were chosen by what the target was worked out from, such as `y` for `y * 2`. If a column of another file has the same values as the target (compared from 100 rows on), that can be chance, so you only get the warning and nothing is left out. A match without time only warns about such columns and tables, because nobody can say there what was known by then.
- **A figure that was worked out with the target** can tell the answer whatever date it carries. An example is the highest value of each patient, dated by their first visit. The page, the note of the saved table, the split and the run name such a column in every way of matching. It is not named if its date is the date of its own values, such as a daily average that is dated by its day. A running total is named too, even if it only looks back. If you know that it was there by then, answer "Yes, I know it before" where you choose the inputs. That ends the question and the warning at the split. The same goes for a query that joins two tables, or a table with itself, and shows the date of one beside a target from another row. A whole row used as one value, such as `to_json(b)` or `struct_extract(b, 'x')`, counts as all columns of its table, so also as the target.
- **Several rows at the same moment.** If one ID has two rows at the same moment and they differ, the one further down in the file counts. The page and the note of the saved table say for how many IDs that is so, and so do predictions from the original tables. If another one should count, take the wrong ones out first with a filter step.
- **To predict the laboratory value itself**, start from the laboratory table, one row per result, and add a summary of the log before the *sample* was taken. If you start from the log, one result stands on thousands of rows. The app warns you, because the model then finds its answers again among the test rows.
- **Give the ID the use "Group"** when you set test rows aside, so all rows of one product or patient are on one side. If tables only share the time, use "Time". The app says so if you forget it. An ID with many rows still counts more in the training and in the scores than one with few.
- **New rows** have to be combined in the same way: `p.combine("log_may", "lab_may", like="log_with_lab", save="may")`, or `--like log_with_lab`. A saved model names the rule for each such column in its card, in its manifest and under `/v1/schema`. A single row that is sent over HTTP or a stream must already hold the last known value.
- **Statistics** count rows. Ten thousand rows with one result are still one result, so compare results in the laboratory table.
- **Forecasts** can use laboratory values with the use "known only afterwards" (`until_now`): the model sees the last known one and its age.

**What is left out, and why.** Straight lines between two results use a later one, so a model would know the future. Gaussian processes and state-space models give a value with a range for every moment. They need many results for each ID and assumptions about how the value moves, and they too lean on later rows unless they are fitted again for each moment. If you need them, make the column elsewhere and import it. For a picture, "Fill from the row before or after" draws a straight line between two values.
Further reading: [tables as of a moment](https://docs.databricks.com/aws/en/machine-learning/feature-store/time-series), [`merge_asof` in pandas](https://pandas.pydata.org/docs/reference/api/pandas.merge_asof.html), [pitfalls with laboratory and process data](https://arxiv.org/pdf/2211.06440), [visit windows in clinical studies](https://onbiostatistics.blogspot.com/2018/12/visit-window-for-longitudinal-studies.html?m=1), [Gaussian processes and simpler ways compared](https://pmc.ncbi.nlm.nih.gov/articles/PMC6561479).

### Where a column comes from

Click a column on the Data page. Under its values stands where it comes from, such as "average of lab in visits with the same patient, by visited, up to admitted, not on the day itself. From visits.csv, after 'make blank in lab: 999'". Below it are the columns that were made from it, in all tables, and the runs and live models that use it.

```
ithax-ml origin ready              # one sentence for each column
ithax-ml origin ready average_lab  # with every step, and what uses it
p.origin("ready", "average_lab")
```

- **The target.** A column that was made from the target is marked, also if that happened in another table or many steps ago. "Set test rows aside" names it too. Earlier values of the target that were known by then are told apart, because they are fair to use.
- **Where the trail ends.** A typed query and a Python function can do anything with a column. There the app says that it cannot follow, and does not guess.
- **Reports, models and exports** take the sentences along. The model card and `/v1/schema` say how each input was made before it was in the table, so whoever sends new rows can do the same.

## Data engineer

**When the import asks.** Three things in a CSV file are questions, because a wrong guess gives wrong numbers later:

- *A first row that looks like data.* `--header-row 0` means that the file has no names; the columns are then `column 1`, `column 2`. `--header-row 1` means that these are the names.
- *Many lines with too few values.* If a value in the middle is missing, the ones behind it stand under the wrong names. `--short-lines leave_out` leaves these lines out, `--short-lines keep` reads them with blanks at the end.
- *Lines with too many values.* `--long-lines leave_out` leaves them out.

Lines that are left out are kept beside the import, in `left_out.csv`.

**Files from SAS, SPSS and Stata.** `.sas7bdat`, `.xpt`, `.sav`, `.zsav`, `.por` and `.dta` are added like any other file. The text of a column, such as "How satisfied are you?", stands under its name, and names for codes ("1 = low") come along: charts show the names, and every calculation keeps the codes. Codes that an SPSS file marks as missing become blanks, and so do the letters that SAS and Stata write in place of a number. The notes count them: "q1: 1 answer marked as missing (99 = refused)". Lengths of time become hours, as from Excel: 26:30 is 26.5. SAS keeps names for codes in a `.sas7bcat` file. Choose it together with the SAS files; one that lies in the same folder as `formats.sas7bcat`, or under the name of the data file, is found without that. An SPSS portable file (`.por`) can also hold names, and an `.xpt` file never does. When next month's file comes, names that you gave yourself stay.

**Update a table from its file.** A table remembers where its file lay. When the file has grown, press "Update" under "File", and the app reads it again with the same settings:

```
ithax-ml refresh orders            # several names are fine
```
```python
p.refresh("orders")
```

- *Nothing new?* Then nothing changes, and the table keeps its version.
- *A folder that became one table* is read again as a whole, and the answer names the files that are new.
- *Compared as always.* The new rows are held against the old ones. A type that no longer fits stops the update, unless you say `--accept-blanks` or `--own-type`.
- *Locked test rows stay locked.* The same rows are found again in the new file. If even one cannot be found, because it is gone or a value in it changed, the update stops and says how many. Then add the file by hand and set test rows aside again.
- *Tables, runs and queries made from it* are named as out of date. They are not made again by themselves.
- *A file that was sent through the browser* has no place on the computer. "Update from a newer file…" asks for one. The page only reads files in folders the app was started with; add one with `--root`.

For a job that runs every night, the exit codes are 0 when all went well, also when nothing was new, 3 when the new file does not fit, 8 when the test rows are in the way, and 9 when the file could not be reached or was still being written, so that the job can try again later.

The place of the file is kept in the project's `project.toml` only, never in a report or an exported model.

**Rows from your own Python.** For a source that the app does not read, such as a web service, fetch the rows in your script and hand them over: a Polars, pandas or Arrow table.

```python
p.add(frame, "orders", origin="orders of June, from the shop database")
```

The words of `origin` stand wherever the name of a file would, also in the report. The connection and the password stay in your script: words that look like `user:secret@host` are refused. Under the same name the rows replace the ones there and are compared with them, as for a file.

**Read more than CSV.** Excel, JSON, Parquet, partitioned Parquet folders, SQLite and DuckDB files work, and so do files from SAS, SPSS and Stata. For a database with more than one table, give the query. SQLite files use SQLite's SQL. Lengths of time in Excel, such as 26:30, are read as hours: 26.5. Empty lines in a CSV file are passed over, and the notes of the table say how many.

```
ithax-ml add shop.db --name orders --sql "SELECT o.id, c.region, o.total FROM orders o JOIN customers c ON c.id = o.customer"
ithax-ml add "sales/year=*/*.parquet" --name sales
```

**Combine tables from different files.** Import each one, then see [Combine tables](#combine-tables), or query them together. `-` reads the query from standard input.

```
ithax-ml query - --save sales_by_region < sales_by_region.sql
```

A result larger than memory allows is worked out on disk. A total that does not fit a 64-bit whole number is an error, never a rounded value.

**Guard a hand-over with a contract.**

```
ithax-ml contract passengers > passengers.toml
ithax-ml check new.csv --contract passengers.toml
```

The draft holds the types and the share of missing values of the table you started from. Edit it before you use it. Under `[rows]` it holds the number of rows of that table and refuses a file with less than half of them, because it was probably cut short. Take `expected` and `max_drop_pct` out if smaller files are normal, such as rows to predict. You can add a freshness rule:

```toml
[freshness]
column = "updated_at"
max_age = "26h"
```

`check` reports all problems at once and ends with code 3. It also points at columns that look renamed. Put `--data-contract passengers.toml` on `score` to refuse a bad file before scoring. A new label gives a warning. A contract may also hold `min`, `max`, `allowed` and `pattern` for a column, and whole rules under `[[rules]]`, as the table has them.

**Score a stream.** Records are JSON, one per line, from a growing file or from standard input.

```
ithax-ml stream --model survival --in events.jsonl --out scored.jsonl
```

- From a file, delivery is *at least once*. After a crash the last batch may appear twice. Drop duplicates by `source` and `offset`.
- From standard input there is no replay, so delivery is best effort.
- Each record is answered on its own. If the table fills blanks from the row before or after, this is left out here, and the blanks are counted, because the answer would depend on where a batch ends. For records that are a history in order, add `--fill-from-batch`. Over HTTP it is `"fill_from_rows": true`. A file is always filled.
- Records that cannot be scored go to `scored.jsonl.rejects.jsonl` with the reason and the original bytes.
- Stop it with Ctrl+C or the usual stop signal of systemd and Docker: the batch at hand is finished, and the position and the record of use are saved. If the file is replaced by another one while the stream runs, it stops with exit code 3 before the first new row. Two streams cannot write to the same output.
- To read from Kafka or another broker, write a class with `poll` and `commit` like `FileSource` in `stream.py`. None is included.

## AI assistants

`ithax-ml mcp` is a server for the Model Context Protocol (MCP). An app such as Claude starts it on your computer and talks to it directly. It opens no port.

**Connect it.** The page **Project settings and log** shows three steps for Claude Desktop and Claude Code, with the text to copy. Install the extra first with `uv tool install "ithax-ml[mcp] @ https://github.com/Gravelaw/LowcodeMLtoolkit.jl/archive/main.zip"`. If you already use the GPU extra, write `[gpu,mcp]`. The same steps in the terminal:

```
ithax-ml mcp my-projects --root path/to/data --setup
```

- *Claude Code*: run the `claude mcp add` line it prints. `/mcp` then lists `ithax-ml`.
- *Claude Desktop*: paste the JSON into Settings, Developer, Edit Config. If the file already has other servers, add only the `ithax-ml` part. Quit the app and open it again.
- *Connected before the app was renamed?* The entry `lowcodeml` still works. If you add the new one, remove the old one, or the assistant sees every tool twice.
- *Cursor and other apps*: paste the same JSON into their own MCP file.

`my-projects` is an existing folder that holds your projects. The assistant can import files from it and from each `--root`, and from nowhere else.

**Check that the chat is connected before you start.** The chat has to list `ithax-ml` among its tools. In Claude Code, `/mcp` shows it. In any app you can ask "Which projects do I have in Ithax-ML?": a connected chat answers at once with `list_projects`. If it starts to look through folders or wants to run a command, it is not connected. A chat in another app, or one that reaches your computer from the web, may not have the connection that you set up in Claude Desktop.

This matters, because "Results only", the questions below and the list of what an assistant did hold for the connection only. An assistant that may open files or run commands on your computer can go around all three: it can read the files of a project, or remove a table with the installed program, and nobody asks you. In such a chat, allow commands one by one, or don't use it for this data.

**Ask for a result, not for a tool.**

- "What is in the passengers table, and is anything wrong with it?"
- "Why did the average order fall in March? Test whether the difference is real."
- "Train three models on churn, compare them, and explain the best one."
- "Forecast the next eight weeks for each shop and add the result to the report."

**What it can do.** Everything it makes is in the project folder, so the workbench shows it after a reload. A star marks tools that change something. Streaming, the HTTP service and your own `steps.py` stay with you.

| About | Tools |
| --- | --- |
| Projects | `list_projects`, `create_project`*, `practice_project`*, `set_project_task`* (asks), `describe_project`, `disk_space`, `free_disk_space`* (asks), `storage`, `change_storage`* (asks), `wait_for_job`, `finish_job`*, `cancel_job`* |
| Data | `list_files`, `look_at_file`, `import_file`* (asks), `import_together`* (asks), `refresh_table`* (asks), `profile_table`, `set_columns`* (asks), `name_outcomes`*, `rename_columns`* (asks), `name_codes`*, `column_origin`, `similar_spellings`, `check_formula`, `check_rules`, `set_table_rules`*, `check_file`, `suggest_cleaning`, `suggest_fills`, `preview_table_step`, `set_table_steps`* (asks), `look_at_new_file`, `do_again`* (asks), `query`, `save_query`* (asks), `try_combine`, `save_combine`* (asks), `suggest_names`, `save_unmatched`* (asks), `try_reshape`, `save_reshape`* (asks), `write_table`*, `saved_things`, `save_for_all_projects`*, `use_saved_fixes`*, `add_saved_file`*, `write_saved_file`*, `delete_saved_thing`* (asks), `remove_table`* (asks), `month_filters` |
| Explore | `overview`, `about_column`, `stands_out`, `compare_tables`, `summarize`, `chart`, `list_borders`, `saved_charts`, `save_chart`*, `list_dashboards`, `read_dashboard`, `add_to_dashboard`*, `value_spread`, `averages`, `grouped_bars`, `explain_change`*, `describe_groups`*, `compare_groups`*, `compare_visits`*, `compare_shares`*, `compare_ab`*, `compare_steps`*, `check_agreement`*, `survey_estimates`*, `time_trend`*, `plan_rows`, `relate_columns`*, `regression`*, `time_from_dates`*, `survival_curves`*, `survival_factors`*, `survival_table`*, `test_log`, `test_again`*, `set_question`*, `clustermap`, `time_pattern`, `find_groups`*, `name_groups`*, `find_unusual`*, `compare_unusual`*, `make_check_list`*, `check_lists`, `read_check_list`*, `save_result`* (asks) |
| Models | `split_data`* (asks), `model_options`, `add_metric`* (asks), `set_preparation`*, `preview_preparation`, `prepared_table`*, `network_options`, `get_network`, `check_network`, `save_network`*, `train_model`*, `get_run`, `note_run`*, `compare_runs`, `score_by_group`, `explain_model`, `explain_prediction`, `try_row`, `column_effect`, `rows_to_handle`, `largest_errors`, `find_weak_spots`*, `backtest`, `final_evaluation`* (asks) |
| Use a model | `forecast`, `keep_forecast`*, `kept_forecasts`, `correct_forecast`*, `compare_forecast`*, `score_table`*, `export_run`*, `register_model`*, `model_card`, `check_model`, `compare_versions`* (asks), `promote_model`* (asks), `rollback_model`* (asks), `check_drift`, `model_in_use`, `add_outcomes`*, `outcomes_arrive`* (asks), `train_again`*, `origin_of_predictions`, `draft_contract` |
| Report | `add_to_report`*, `read_report`, `write_report`*, `update_report`*, `save_report`* (asks) |

**What it has to ask you.** These need your yes, in a form that the assistant cannot fill in:

| Action | Why |
| --- | --- |
| Score on the test rows | It is only honest once, and it is recorded |
| Make a version live, or roll back | It changes what others use |
| Remove or replace a table | Later work would use other rows |
| Change how tables are stored | Every stored table is moved, and older versions of the app cannot open DuckDB files |
| Replace a title or summary that you wrote for the report | They are your words |
| Split again, change the task or the target, or import the split file once more | The locked test rows could be seen |
| Take the use Group or ID away from a column, or count people by one more | It no longer knows who a number is about |
| Change the use or the name of a column that looks like it names people | The same. The form also says how you can tell it that the column stands for things |
| Turn free text into labels | Values that several rows share would be sent |
| Take the names of columns from a row you name | A row of data would be sent as names |
| Import a file in which every column holds text, if no column of the project has such a name | The app cannot tell whether the first row holds names or data. If it is data, say no, and the assistant can import the file without names |

Your name goes into the audit log, with the note that an assistant asked. Some apps cannot show such a form. The tool then refuses and tells you the command to run yourself. Without the connection there is no form and no refusal: see "Check that the chat is connected".

**What leaves your computer.** What an assistant receives goes to the company behind its language model. Every project therefore starts with "Results only". You change it under **Project settings and log**, or with a command. No tool can change it. It holds only for a chat that is connected to Ithax-ML.

**What "Results only" can do.** If you ticked every column that names people, an assistant gets totals, averages and middle values, but no names and no rows. Two answers together, such as everybody and then everybody without one ward, can still show the number of one person. A table with a column for each person is not protected.

| | Results only | Results and rows |
| --- | --- | --- |
| Totals, averages, tests, scores | Yes, for groups of at least 5 with a value in the column | Yes |
| Names of tables and columns | Yes | Yes |
| Labels, such as a city | If at least 5 rows or people share them | Yes |
| Single rows, free text, ids, names of people | No | Yes |
| Smallest and largest value | No. The 5% and 95% points stand in for them, where at least 5 people lie on each side | Yes |
| Why one row got its answer, the largest errors | No | Yes |
| Locked test rows | No | No |

- **You say once for each imported table which columns name people.** Until then an assistant gets its columns and its number of rows, and no other number. Under **Project settings and log**, look at the ticks, change what is wrong, and save: one button answers for all tables. Listed are the columns whose values come back in several rows and are no measured numbers. The ticks from the start are only a guess, by the use Group, by words for people in some twenty languages, and by what the values look like. In the terminal: `ithax-ml assistants --people staff.emp_no shops`. A table without a column behind it has none that names people. If a column of people has no tick, an assistant can get numbers of a single person. No assistant can answer for you, but its question tells you the command.
- An answer holds for the tables made from that one, for a newer file, and after "Do everything again with a new file". Only a new column is asked about. If the column of people is gone, the question comes back. The practice project is answered already.
- At the end every answer is looked up once more in the columns that name people. A name, a code with a letter or a number of four or more digits that is found there is replaced by "(not sent)", and the record says so.
- Every number and every date about an imported table, and about a table made from it that you did not allow, passes one more look, for the lowest and highest values of each column. These are the values that fewer than 5 people reach. If one has four or more digits, or is a day, it is taken out of the answer, whichever tool gave it. Now and then an average that is equal to such a value goes along with it.
- The first row of a file that is not imported yet can be a row of data. If it does not look like the names of columns, it is not sent, and you are asked before such a file is imported. A table whose file came back without the names of its columns is not updated by an assistant; do it yourself on the table, under File.
- A file that is not in the project yet is counted by people too. If it has a column that nobody answered for, import it first.
- People are then counted, not rows: a patient with 20 visits is one.
- If a column names things, such as shops or machines, leave it without a tick, or take the tick away later. In the terminal: `ithax-ml assistants --things sales.shop`, which adds to your earlier answers. Its values are then sent like any label, an assistant may forecast each shop, and a report counts rows instead of shops. The answer belongs to that column of that table. It stays when the column is renamed or copied, and another table with a column of the same name needs its own.
- If a table has a column for each person, such as the marks of a class with a column for each pupil, every average of a column is one of a single person. Three or more number columns that are called like full names have a tick, and with it they are closed: an assistant learns not even their names. First names alone, or codes, are not recognised as names of columns. Close such columns yourself under "More choices".
- 5 is the smallest group of your report. If you change it there, it changes here too.
- Small groups are left out before anything is worked out, drawn or written. So a sentence, a panel or a dashboard never rests on them. If a total would tell about the one that is gone, a second group is left out with it. To compare two larger groups, the assistant can name them.
- If fewer than 5 people have a blank in a column, their number of blanks is not said. With one file for each patient it would be the number of rows of the one whose file lacks the column. If the assistant removes such rows in a new table, its number of rows still tells how many they were. If more people have a blank in the column, the blanks of each group are said, also where a group has only a few.
- Only people with a value count. If a column is filled in for one patient, nothing about its values is sent, however many rows the table has.
- A group in which one person has more than half of the rows counts as that one person, because its numbers say what that one is like.
- The middle value, and every other point such as the 95% point, is the value of somebody. It is sent only if at least 5 people have that value or less, and at least 5 that value or more.
- Every number needs a count of the people behind it, and is looked up in the table once more before it leaves. One without a count is left out, also when a later version of Ithax-ML has a tool that nobody checked for this.
- From a report, the assistant gets a result only if the people behind it were counted when it was kept. If a result says "nobody counted the people", update it.
- An answer that left something out says so under `not_sent`.
- A table that lost the column of people sends only its columns and its number of rows, because nobody can tell how many people are behind it. An example is the average of each ward, made with "Combine tables", "Reshape" or SQL: a ward can have one patient. It does not matter who made the table, or if you set the use Group later. The same holds for every table that an assistant makes with its own SQL. You can allow the numbers under **Project settings and log**. A new version of the table asks again. A table that keeps the column of people needs no choice, and neither do cleaning steps.
- The values that you typed into a fix or a filter stay here, since `income != 93101` names the income of somebody. The assistant sees `income != …`, also in the sentences about where a column comes from, in saved fixes and in the filters of a dashboard. It can keep such a fix by its number when it changes the others.
- If "Reshape" makes a column for each person, such as `points_Anna Smit`, the assistant sees that there is a column, but not its name.
- Some columns can be closed fully. For an assistant they do not exist, not even their names.
- When an assistant imports a file that another project knows, closed columns stay closed, and the uses ID and Group come along.
- Numbers of rows below 5 are not told apart from none. A step that would mark fewer than 5 people, or copy one person's value to others, is refused.
- **This prevents sending rows by accident. It does not stop an assistant that tries to work them out. For data that must not leave, close the columns or use no assistant.** For example, two totals that differ by one person can be subtracted, and a query that fails or not answers yes or no.

```
ithax-ml assistants                      # what is sent, and who was here last
ithax-ml assistants --send rows          # allow rows; --send results ends it
ithax-ml assistants --never salary name  # close columns; --never alone opens them again
ithax-ml assistants --people visits.patient shops  # patient names people in visits, and no column of shops does
ithax-ml assistants --things sales.shop  # each shop in the table sales is a thing, not a person
ithax-ml assistants --allow visits_2025  # send the numbers of a table without a column of people; they can show values of one person
```

In Python: `p.assistants(send="results", never=["salary"], allow=["visits_2025"])`.

**What it did.** Each call is written into `assistant.jsonl` in the project: when, which app, which tool, the tables, columns and runs it named, how many rows it got from SQL, and whether it was refused. No values, formulas or SQL are kept. You see the list under **Project settings and log**, with `ithax-ml log --assistant`, or with `p.log(by="assistant")`. After 90 days a line is deleted; `--keep-days` changes that. If the line cannot be written, nothing is changed. In the audit log and the list of tests, whatever an assistant did is marked.

**Fewer tools.** Under **Project settings and log**, "Give it fewer tools" changes the text that you copy: an assistant that may only read, or one that gets only some kinds of tools. What is left out does not exist for it, and its instructions get shorter. One that may only read changes no table, model or report and trains nothing. Ithax-ML still keeps what it worked out, to be faster next time, and the list of what the assistant did; both count toward disk space. In the terminal:

```
ithax-ml mcp my-projects --read-only
ithax-ml mcp my-projects --tools data,explore
```

**In the report**, an assistant can add headings and texts, marked as its own. It may not type a number, only take one in from a result. It can prepare an update; you take it.

**Long work.** Training runs in its own process. After 45 seconds the assistant gets a job number and checks again. Closing the app stops the work that it started.

**Check the answer.** An assistant can still choose a wrong column or draw a wrong conclusion. The numbers in the report are always computed by Ithax-ML, and a title or comment from the assistant is marked as one.
