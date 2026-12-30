# AI assistants

Claude, or another app that speaks MCP, can do the steps for you: clean, chart, test, train, forecast and write the report. The app starts `ithax-ml mcp` on your own computer, and no port is opened.

**What an assistant receives goes to the company behind it.** With **Results only**, the setting at the start, it gets totals and averages, but no names and no rows, once you [say which columns name people](#say-which-columns-name-people).

## Connect it

```
uv tool install "ithax-ml[mcp]"
ithax-ml mcp my-projects --root path/to/data --setup
```

`my-projects` is the folder with your projects. The assistant can import files from it and from each `--root`, and from nowhere else. A link to a project in another folder is only opened if you name that folder with `--root`.

| App | What to do with the text that is printed |
| --- | --- |
| Claude Code | run the `claude mcp add` line |
| Claude Desktop | paste it into Settings, Developer, Edit Config, then quit and open the app again |
| Others | paste it into their own MCP file |

The page **Project settings and log** has the same text to copy.

Then ask "Which projects do I have in Ithax-ML?". A connected chat answers at once. If it starts to look through folders or wants to run a command, it isn't connected.

## Ask for a result, not for a tool

- "What is in the passengers table, and is anything wrong with it?"
- "Why did the average order fall in March? Test whether the difference is real."
- "Train three models on churn, compare them, and explain the best one."
- "Forecast the next eight weeks for each shop and add the result to the report."

Everything it makes is in the project, and the workbench shows it after a reload. [All its tools](reference/assistant-tools.md)

## What it has to ask you

It needs your yes, in a form it can't fill in, before it

- scores the test rows, splits again, or changes the target
- makes a version live or rolls back
- replaces or removes a table, or changes how tables are stored
- replaces words that you wrote in the report, or a report that you saved as a file
- turns values that don't fit a column into blanks, or takes away all cleaning steps of a table
- saves fixes for all projects that hold values you typed
- changes which columns stand for people
- says what a column means, adds a category that no row has or its rule, or marks a list as complete
- imports a file whose first row could be data instead of names

If the assistant's app can't show such a form, the action is refused and you get the command to run yourself.

It can't take a file out of a project with **Results only** into one that sends rows. You can, on the page.

**All this holds for the connection only.** An assistant that may also run commands or open files on your computer can go around it. In such a chat, allow commands one by one.

## What leaves your computer

Every project starts with **Results only**. You change it under **Project settings and log**.

| | Results only | Results and rows |
| --- | --- | --- |
| Totals, averages, tests, scores | for groups of at least 5 people | yes |
| Names of tables | yes | yes |
| Names of columns | once you said which name people; until then "column 3" | yes |
| Tables and columns of a [connected database](data/databases.md): names and explanations | yes, see [below](#what-it-sees-in-a-database) | yes |
| Labels, such as a city | if at least 5 share them | yes |
| [Categories that no row has](data/columns.md#categories-that-no-row-has) | only how many | yes |
| Single rows, free text, ids, names of people | no | yes |
| Smallest and largest value | no; the 5% and 95% points stand in | yes |
| Why one row got its answer | no | yes |
| Locked test rows | no | no |

If something was left out, the answer says so.

## Say which columns name people

You do this once for each imported table. Until then, an assistant gets the types of its columns and the number of rows, and nothing else.

Under **Project settings and log**, look at the ticks, change what is wrong, and save. The ticks from the start are only a guess.

- **People** need the tick. Then people are counted, not rows: a patient with 20 visits is one. Without it, an assistant can get numbers of a single person.
- **Shops or machines** need none. Their values are sent like any label.
- **Names of columns that are really values** mean that the file has no header. Import it again with `--header-row 0`.
- **Tables without a column of people**, such as an average for each ward, send no numbers until you allow it.
- **Closed columns** don't exist for an assistant, not even their names.

Your answer also holds for newer files and for tables made from this one. If a newer file brings a new column, an assistant hears only its place, until you save this page again or say yes to the question that lists the new names.

## What it sees in a database

If you connected a [database](data/databases.md), an assistant can read the names and explanations of its tables and columns, also under **Results only**. A table with a column for each person shows those names.

- **No rows are read there.** It copies a table only after your yes, and then you [say which columns name people](#say-which-columns-name-people), as for a file.
- **A name that is itself a number, a date or an e-mail address** is told as "column 3".

If the names themselves must not leave, remove the connection before you work with an assistant, or connect with an account that doesn't see those tables.

## What stays possible

"Results only" prevents sending rows by accident. An assistant can still learn something about one person from

- two answers together, such as everybody, and everybody without one ward
- a table with a column for each person, such as a pupil's marks
- a table that you allowed.

For data that must not leave, close the columns or use no assistant.

```
ithax-ml assistants                      # what is sent, and who was here last
ithax-ml assistants --send rows          # allow rows; --send results ends it
ithax-ml assistants --never salary name  # close columns
ithax-ml assistants --people visits.patient shops  # patient names people; no column of shops does
ithax-ml assistants --things sales.shop  # each shop is a thing, not a person
ithax-ml assistants --allow visits_2025  # send the numbers of a table without a column of people
```

## Give it less

```
ithax-ml mcp my-projects --read-only
ithax-ml mcp my-projects --tools data,explore
```

## See what it did

`ithax-ml log --assistant` lists each call: when, which app, which tool, tables and columns, and whether it was refused. Values aren't kept. In the report, its texts are marked as its own, and it can't type a number, only insert one from a result.

An assistant can still choose a wrong column or draw a wrong conclusion. Check its answer.
