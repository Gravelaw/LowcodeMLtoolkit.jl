# AI assistants (MCP)

Claude, or another app that speaks [MCP](https://modelcontextprotocol.io), can work in your projects: clean, chart, test, train, forecast and write the report. The app starts `ithax-ml mcp` on your own computer, and no port is opened.

**What an assistant receives goes to the company behind it.** With **Results only**, the setting at the start, it gets totals and averages, but no names and no rows, once you [say which columns identify people](#say-which-columns-identify-people).

## Connect it

**1. Install the part for assistants.** Close Ithax-ML first, and [name your other parts again](start/install.md#optional-parts).

```
uv tool install "ithax-ml[mcp]"
```

**2. Print the text for your app.** Use a folder that exists already.

```
ithax-ml mcp my-projects --root path/to/data --setup
```

`my-projects` is the folder with your projects. The assistant can import files from it and from each `--root`, and from nowhere else. A link to a project in another folder is only opened if you name that folder with `--root`.

**3. Give the text to the app.**

| App | What to do |
| --- | --- |
| Claude Code | Run the line that begins with `claude mcp add`, then start `claude` |
| Claude Desktop | Open Settings, Developer, Edit Config. Paste the text and save. Quit the app and open it again |
| Cursor and others | Paste the same text into their own MCP file |

If the file already lists other servers, add only the part `ithax-ml`.

**4. Ask** "Which projects do I have in Ithax-ML?" A connected chat names them at once. If it looks through folders or wants to run a command, it isn't connected. In Claude Code, `/mcp` shows the connection.

In the browser, the same text is under the project's name at the top left, **Project settings and log**, **Work with an assistant**.

## Say which columns identify people

Do this once for each table you import. Until then, an assistant gets only the types of its columns and the number of rows.

1. Open **Project settings and log** and go to **What an assistant may receive**.
2. Look at the ticks. They are only a guess.
3. Tick each column that says who a row is about, such as a patient or a customer number.
4. Press **Save the choice**.

![Results only is chosen under What an assistant may receive. Below stand the columns that identify people, and the button Save the choice.](images/assistants-light.png)

- **People** are counted, not rows: a patient with 20 visits is one. Without the tick, an assistant can get numbers of a single person.
- **Shops or machines** need no tick. Their values are sent like any label.
- **A table without a column of people**, such as an average for each ward, sends no numbers until you allow it. The same holds for a table that an assistant makes with its own SQL. For totals, ask it to use the first table.

Your answer also holds for newer files and for tables made from this one. A new column in a newer file is told only by its place, until you save this page again.

## Ask for a result, not for a tool

- "What is in the passengers table, and is anything wrong with it?"
- "Why did the average order fall in March? Test whether the difference is real."
- "Train three models on churn, compare them, and explain the best one."
- "Forecast the next eight weeks for each shop."

Everything it makes is in the project; reload the browser to see it. Check its answers: an assistant can choose a wrong column or draw a wrong conclusion.

## What it has to ask you

It needs your yes, in a form it can't fill in, before it

- scores the test rows, splits again, or changes the target
- renames a project that has a live model, a daily update, or a file that another project reads
- makes a version live, takes one out of use or goes back
- replaces or removes a table, or changes how tables are stored
- copies a table from a database
- replaces words that you wrote in the report, or a report that you saved as a file
- turns values that don't fit a column into blanks, or takes away all cleaning steps of a table
- saves fixes for all projects that hold values you typed
- changes which columns stand for people
- takes away or changes a rule or a cleaning step that you made
- sets the [rules that answers must meet](model/compare.md#rules-that-answers-must-meet)
- saves a score made from a formula, with **Results only**
- says what a column means, adds a category that no row has or its rule, or marks a list as complete
- imports a file whose first row could be data instead of names.

If the app can't show such a form, nothing happens, and you get the command to run yourself. Under **Results only**, whether a model meets the rules for its answers is shown to you alone. An assistant can't delete a project, and it can't take a file out of a project with **Results only** into one that sends rows.

**All this holds for the connection only.** An assistant that may also run commands or open files on your computer can go around it. In such a chat, allow commands one by one.

## What leaves your computer

| | Results only | Results and rows |
| --- | --- | --- |
| Totals, averages, tests, scores | for groups of at least 5 people | yes |
| Names of tables | yes | yes |
| Names of columns | once you said which identify people; until then "column 3" | yes |
| Tables and columns of a [connected database](data/databases.md): names and explanations | yes, see [below](#what-it-sees-in-a-database) | yes |
| Labels, such as a city | if at least 5 share them | yes |
| [Categories that no row has](data/columns.md#categories-that-no-row-has) | only how many | yes |
| Single rows, free text, ids, names of people | no | yes |
| Smallest and largest value | no; the 5% and 95% points stand in | yes |
| Why one row got its answer | no | yes |
| Past forecasts beside what happened | no, only the average error of each series | yes |
| Closed columns, even their names | no | no |
| Locked test rows | no | no |

If something was left out, the answer says so. You change this on the same page, or with commands:

```
ithax-ml assistants                      # what is sent, and who was here last
ithax-ml assistants --people visits.patient shops  # patient identifies people; no column of shops does
ithax-ml assistants --things sales.shop  # each shop is a thing, not a person
ithax-ml assistants --allow visits_2025  # send the numbers of a table without a column of people
ithax-ml assistants --never salary name  # close columns
ithax-ml assistants --send rows          # allow rows; --send results ends it
```

`--allow` takes the place of the earlier list, so name all tables again.

A closed column also closes those with its name in theirs: `income` closes `net income` and `income (EUR)`. In a file without column names nothing shows which column is closed, so import such files yourself. A table that you saved from your own SQL with `income as z` still shows those values: close `z` too. So does a column that you work out from a closed one. A model that learned a closed column as its outcome is closed too: assistants see only its place in the list of runs.

### What stays possible

"Results only" prevents accidents. An assistant can still learn something about one person from

- two answers together, such as everybody, and everybody without one ward
- a table with a column for each person, such as a pupil's marks
- a table that you allowed.

For data that must not leave, close the columns or use no assistant.

### What it sees in a database

If you connected a [database](data/databases.md), an assistant can read the names and explanations of its tables and columns, also under **Results only**. A name that is itself a number, a date or an e-mail address is told as "column 3".

It reads no rows there. It copies a table only after your yes, and then you [say which columns identify people](#say-which-columns-identify-people), as for a file.

If the names themselves must not leave, remove the connection first, or connect with an account that doesn't see those tables.

## Give it fewer tools

It has 166 tools in six groups. Some assistants choose better among fewer. Add one or both of these when you print the text in step 2, then connect again:

```
ithax-ml mcp my-projects --read-only --setup
ithax-ml mcp my-projects --tools data,explore --setup
```

`--read-only` leaves the 75 tools that change no table, model or report. The groups are `projects`, `data`, `explore`, `model`, `deploy` and `report`; the tools for projects always stay. [All tools by group](reference/assistant-tools.md)

## See what it did

**Project settings and log**, **What the assistant did**, or:

```
ithax-ml log --assistant
```

Each call is listed: when, which app, which tool, tables and columns, and whether it was refused. Values aren't kept. The list goes back 90 days; `ithax-ml assistants --keep-days 30` changes that. In the report, its texts are marked as its own, and it can't type a number, only insert one from a result.

### The audit log

Below it, the **Audit log** lists the main changes in the project, by you or by an assistant. In a terminal: `ithax-ml log`.

- **Assistant settings changed** tells only what is different from before, such as "No longer identify people: orders.customer_id".
- **Log is unbroken** means that no line was changed, or removed between others. A missing end, or a log written anew as a whole, would not show.

## If it doesn't work

| What you see | What to do |
| --- | --- |
| "The part for AI assistants is not installed" | Run the command that the message shows |
| The chat doesn't know Ithax-ML | Quit the app fully and open it again. Then print the text once more and compare it with the file |
| It worked until you moved the folder or installed anew | Print the text again: it holds full paths |
| A file can't be found | Put it into the folder with your projects, or name its folder with `--root` |
| An answer has less than you expected | Read what it says was left out, then look at **What an assistant may receive** |
| "This app cannot ask them" | Run the command from the answer yourself |
