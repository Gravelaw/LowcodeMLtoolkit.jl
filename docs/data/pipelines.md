# Keep a table up to date

A pipeline makes a finished table again from its sources: it copies from the [database](databases.md), reads new and changed files, repeats your fixes, combines and checks your rules. All tables are replaced at once. If anything fails, all stay as they were.

## Make one

1. Prepare the finished table as usual: copy, clean, set [rules](columns.md#rules), combine.
2. On **Data**, open it, press its first step and choose **Keep this table up to date…**. The dialog lists what each run does.
3. Press **Update** on the page of the pipeline when you want the rows of now, or let it run [every night](#every-night).

```
ithax-ml pipeline make orders_ready --name "daily orders"
ithax-ml refresh "daily orders"
ithax-ml pipeline status "daily orders"
ithax-ml pipeline back "daily orders"
```

```python
p.keep_updated("orders_ready")
p.pipeline("daily orders").refresh()
```

## When a run stops

It stops if a rule with the level **stop** is broken, or if fewer than half of the last rows come. The page names the rule and shows the rows. **Use these rows anyway…** needs a reason, which is kept.

**Use an earlier version…** takes all tables of the pipeline back together. The last three are kept.

## Models and test rows

When you set test rows aside, the app does it in a copy of the table that stays as it is. So a run never changes a model or its test rows.

In the new rows, the app finds your test rows by the column used as **Identifier**. Without one, a changed test row looks like a new one.

If some aren't found, the run goes on, but no model learns from the table until you decide:

- **Set test rows aside again…** Score a new model on the new test rows only, and an older one on its own.
- **Use these rows anyway…** with a reason:

```
ithax-ml accept-rows orders_ready "Prices were rounded, nothing else changed"
```

## A folder that fills up

Add the folder as one table and make a pipeline for the finished table. Each run reads new and changed files.

A file is read once it has rested for 10 seconds. If a program pauses longer between two lines, give it more time:

```
ithax-ml pipeline change "daily orders" --settle 120
```

Better still, let it write under another name and rename the file when it is complete.

If a single file is gone, its rows stay and the run says so. If the folder is gone, the run stops.

## Copy only what changed

For a large table, open **Settings…** and choose the column that says when a row last changed, and the one that names each row.

```
ithax-ml pipeline change "daily orders" --changed-only orders=updated_at --id orders=id
```

Late and deleted rows are found too. Everything is copied again once a week, or at once with **Copy everything now**.

## Every night

**Update by itself…** shows the finished text for the scheduler of your computer: Windows, systemd or cron. Or let the command hand it over after your yes:

```
ithax-ml pipeline schedule "daily orders" --at 07:00 --create
```

- The computer has to be on at that time.
- Keep passwords in the password store, or in a file that a variable names. The run can't ask you.
- If a server is away or a file is still being written, it tries again after 1, 5 and 15 minutes.

## Hear of trouble

Give `refresh` or `pipeline schedule` a command of your own. It starts at the first failure, and once more when all is well again. It reads what happened as JSON from its standard input.

```
ithax-ml refresh "daily orders" --on-alert "python tell.py"
```

A computer that is off sends nothing. A second one can ask with `ithax-ml pipeline status "daily orders" --on-alert "python tell.py"`. It ends with [code](../start/command-line.md#in-a-script) 5 when the last good run is too old or the last one failed.

## Answers of a model

In **Settings…**, choose a registered model. After each run, its version in production answers for every row, or forecasts. The answers go to a file in the project's folder `exports`. If that fails, the new tables stay and the run counts as failed.
