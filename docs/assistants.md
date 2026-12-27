# AI assistants

`ithax-ml mcp` is a server for the Model Context Protocol (MCP). An app such as Claude starts it on your computer and talks to it directly. It opens no port.

## Connect it

The page **Project settings and log** shows three steps for Claude Desktop and Claude Code, with the text to copy. Install the extra first with `uv tool install "ithax-ml[mcp]"`. If you already use the GPU extra, write `[gpu,mcp]`. The same steps in the terminal:

```
ithax-ml mcp my-projects --root path/to/data --setup
```

- *Claude Code*: run the `claude mcp add` line it prints. `/mcp` then lists `ithax-ml`.
- *Claude Desktop*: paste the JSON into Settings, Developer, Edit Config. If the file already has other servers, add only the `ithax-ml` part. Quit the app and open it again.
- *Connected before the app was renamed?* The entry `lowcodeml` still works. If you add the new one, remove the old one, or the assistant sees every tool twice.
- *Cursor and other apps*: paste the same JSON into their own MCP file.

`my-projects` is an existing folder that holds your projects. The assistant can import files from it and from each `--root`, and from nowhere else.

## Check that the chat is connected before you start

The chat has to list `ithax-ml` among its tools. In Claude Code, `/mcp` shows it. In any app you can ask "Which projects do I have in Ithax-ML?": a connected chat answers at once with `list_projects`. If it starts to look through folders or wants to run a command, it is not connected. A chat in another app, or one that reaches your computer from the web, may not have the connection that you set up in Claude Desktop.

This matters, because "Results only", the questions below and the list of what an assistant did hold for the connection only. An assistant that may open files or run commands on your computer can go around all three: it can read the files of a project, or remove a table with the installed program, and nobody asks you. In such a chat, allow commands one by one, or don't use it for this data.

## Ask for a result, not for a tool

- "What is in the passengers table, and is anything wrong with it?"
- "Why did the average order fall in March? Test whether the difference is real."
- "Train three models on churn, compare them, and explain the best one."
- "Forecast the next eight weeks for each shop and add the result to the report."

## What it can do

Everything it makes is in the project folder, so the workbench shows it after a reload. A star marks tools that change something. Streaming, the HTTP service and your own `steps.py` stay with you.

| About | Tools |
| --- | --- |
| Projects | `list_projects`, `create_project`*, `practice_project`*, `set_project_task`* (asks), `describe_project`, `disk_space`, `free_disk_space`* (asks), `storage`, `change_storage`* (asks), `wait_for_job`, `finish_job`*, `cancel_job`* |
| Data | `list_files`, `import_file`* (asks), `profile_table`, `set_columns`* (asks), `name_outcomes`*, `rename_columns`* (asks), `name_codes`*, `column_origin`, `similar_spellings`, `check_formula`, `check_rules`, `set_table_rules`*, `check_file`, `suggest_cleaning`, `suggest_fills`, `preview_table_step`, `set_table_steps`* (asks), `look_at_new_file`, `do_again`* (asks), `query`, `save_query`* (asks), `try_combine`, `save_combine`* (asks), `try_reshape`, `save_reshape`* (asks), `write_table`*, `saved_things`, `save_for_all_projects`*, `use_saved_fixes`*, `add_saved_file`*, `write_saved_file`*, `delete_saved_thing`* (asks), `remove_table`* (asks), `month_filters` |
| Explore | `overview`, `about_column`, `stands_out`, `compare_tables`, `summarize`, `chart`, `saved_charts`, `save_chart`*, `list_dashboards`, `read_dashboard`, `add_to_dashboard`*, `value_spread`, `averages`, `grouped_bars`, `explain_change`*, `describe_groups`*, `compare_groups`*, `compare_visits`*, `relate_columns`*, `regression`*, `time_from_dates`*, `survival_curves`*, `survival_factors`*, `survival_table`*, `test_log`, `test_again`*, `set_question`*, `clustermap`, `time_pattern`, `find_groups`*, `name_groups`*, `find_unusual`*, `compare_unusual`*, `make_check_list`*, `check_lists`, `read_check_list`*, `save_result`* (asks) |
| Models | `split_data`* (asks), `model_options`, `add_metric`* (asks), `set_preparation`*, `preview_preparation`, `prepared_table`*, `network_options`, `get_network`, `check_network`, `save_network`*, `train_model`*, `get_run`, `note_run`*, `compare_runs`, `score_by_group`, `explain_model`, `explain_prediction`, `try_row`, `column_effect`, `rows_to_handle`, `largest_errors`, `find_weak_spots`*, `backtest`, `final_evaluation`* (asks) |
| Use a model | `forecast`, `keep_forecast`*, `kept_forecasts`, `correct_forecast`*, `compare_forecast`*, `score_table`*, `export_run`*, `register_model`*, `model_card`, `check_model`, `compare_versions`* (asks), `promote_model`* (asks), `rollback_model`* (asks), `check_drift`, `model_in_use`, `add_outcomes`*, `outcomes_arrive`* (asks), `train_again`*, `origin_of_predictions`, `draft_contract` |
| Report | `add_to_report`*, `read_report`, `write_report`*, `update_report`*, `save_report`* (asks) |

## What it has to ask you

These need your yes, in a form that the assistant cannot fill in:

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

Your name goes into the audit log, with the note that an assistant asked. Some apps cannot show such a form. The tool then refuses and tells you the command to run yourself. Without the connection there is no form and no refusal: see "Check that the chat is connected".

**This setting is still being tested. Don't connect an assistant to a project with personal data.** Ordinary answers can still hold an exact value of one person, for example in a report or a chart with panels. This note goes once that is repaired.

## What leaves your computer

What an assistant receives goes to the company behind its language model. Every project therefore starts with "Results only". You change it under **Project settings and log**, or with a command. No tool can change it. It holds only for a chat that is connected to Ithax-ML.

| | Results only | Results and rows |
| --- | --- | --- |
| Totals, averages, tests, scores | Yes, for groups of at least 5 with a value in the column | Yes |
| Names of tables and columns | Yes | Yes |
| Labels, such as a city | If at least 5 rows or people share them | Yes |
| Single rows, free text, ids, names of people | No | Yes |
| Smallest and largest value | No. The 5% and 95% points stand in for them, where at least 5 people lie on each side | Yes |
| Why one row got its answer, the largest errors | No | Yes |
| Locked test rows | No | No |

- People are counted, not rows, when a column has the use Group: a patient with 20 visits is one. Without that use, a column whose name and values look like it is taken, such as patient_id, Kundennummer or matricule. Words for people are known in some twenty languages. For an assistant, a few names or numbers in a column called patient, client or name are taken for people too, if no other column says who the rows are about. Say it yourself to be sure.
- If a table has codes or names that come back and nothing says what they are, an assistant gets no numbers from it until you say once what a row is about. The refusal names the columns. Under **Project settings and log**, tick those that name things, leave those that name people, and save. In the terminal: `ithax-ml assistants --things machines.unit`, or `--things` alone if they all name people. A code with fewer than 5 different values, single names with fewer than 20, and plain numbers under an unknown word are not asked about. If such a column names people, give it the use Group.
- If a column with the use ID or Group names things, such as shops or machines, tick it under "Columns that stand for things, not people". Its values are then sent like any label, an assistant may forecast each shop, and a report counts rows instead of shops. The answer belongs to that column of that table. It stays when the column is renamed or copied, and another table with a column of the same name needs its own. Only you can say so, and a refusal tells you when it would help.
- 5 is the smallest group of your report. If you change it there, it changes here too.
- Small groups are left out before anything is worked out, drawn or written. So a sentence, a panel or a dashboard never rests on them. If a total would tell about the one that is gone, a second group is left out with it. To compare two larger groups, the assistant can name them.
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
ithax-ml assistants --things sales.shop  # each shop in the table sales is a thing, not a person
ithax-ml assistants --allow visits_2025  # send the numbers of a table without a column of people
```

In Python: `p.assistants(send="results", never=["salary"], allow=["visits_2025"])`.

## What it did

Each call is written into `assistant.jsonl` in the project: when, which app, which tool, the tables, columns and runs it named, how many rows it got from SQL, and whether it was refused. No values, formulas or SQL are kept. You see the list under **Project settings and log**, with `ithax-ml log --assistant`, or with `p.log(by="assistant")`. After 90 days a line is deleted; `--keep-days` changes that. If the line cannot be written, nothing is changed. In the audit log and the list of tests, whatever an assistant did is marked.

## Fewer tools

Under **Project settings and log**, "Give it fewer tools" changes the text that you copy: an assistant that may only read, or one that gets only some kinds of tools. What is left out does not exist for it, and its instructions get shorter. One that may only read changes no table, model or report and trains nothing. Ithax-ML still keeps what it worked out, to be faster next time, and the list of what the assistant did; both count toward disk space. In the terminal:

```
ithax-ml mcp my-projects --read-only
ithax-ml mcp my-projects --tools data,explore
```

## In the report

In the report, an assistant can add headings and texts, marked as its own. It may not type a number, only take one in from a result. It can prepare an update; you take it.

## Long work

Training runs in its own process. After 45 seconds the assistant gets a job number and checks again. Closing the app stops the work that it started.

## Check the answer

An assistant can still choose a wrong column or draw a wrong conclusion. The numbers in the report are always computed by Ithax-ML, and a title or comment from the assistant is marked as one.
