# AI assistants

Claude, or another app that speaks MCP, can do the steps for you: clean, chart, test, train, forecast and write the report. The app starts `ithax-ml mcp` on your own computer, and no port is opened.

**What an assistant receives goes to the company behind it. The setting that keeps single people out of its answers is still being tested, so don't connect one to a project with personal data.**

## Connect it

```
uv tool install "ithax-ml[mcp]"
ithax-ml mcp my-projects --root path/to/data --setup
```

`my-projects` is the folder with your projects. The assistant can import files from it and from each `--root`, and from nowhere else.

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
- replaces words that you wrote in the report
- changes which columns stand for people

If the assistant's app can't show such a form, the action is refused and you get the command to run yourself.

**These questions, "Results only" and the list of what it did hold for the connection only.** An assistant that may also run commands or open files on your computer can go around all three. In such a chat, allow commands one by one, or don't use it for this data.

## What leaves your computer

Every project starts with **Results only**. You change it under **Project settings and log**. An assistant can't change it through the connection, but one that may run commands can.

| | Results only | Results and rows |
| --- | --- | --- |
| Totals, averages, tests, scores | for groups of at least 5 | yes |
| Names of tables and columns | yes | yes |
| Labels, such as a city | if at least 5 share them | yes |
| Single rows, free text, ids, names of people | no | yes |
| Smallest and largest value | no | yes |
| Why one row got its answer | no | yes |
| Locked test rows | no | no |

- **Say which column stands for people.** Use it as [Group](model/test-rows.md#say-what-each-column-is-for). Then people are counted, not rows: a patient with 20 visits is one.
- **Say which ones don't.** Codes for shops or machines look like people to the app. Tick them under **Columns that stand for things, not people**.
- **Close a column** and it doesn't exist for an assistant, not even its name.
- A table that lost its column of people sends no numbers until you allow it.
- If something was left out, the answer says so.

This prevents sending rows by accident. It doesn't stop an assistant that tries to work them out, for example by subtracting two totals. For data that must not leave, close the columns or use no assistant.

```
ithax-ml assistants                      # what is sent, and who was here last
ithax-ml assistants --send rows          # allow rows; --send results ends it
ithax-ml assistants --never salary name  # close columns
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
