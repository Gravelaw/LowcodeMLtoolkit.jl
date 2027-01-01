# The command line

Everything the browser does also has a command, on the same project folder. Use it to repeat work, to run a step every night, or because you like to type.

This page shows how commands work. [All commands](../reference/commands.md) lists each one with its options.

## The first five minutes

Open a [terminal](install.md#install-and-open) in the folder for your projects:

```
ithax-ml practice
cd practice
ithax-ml overview customers
ithax-ml roles customers left=target customer_id=id closing_fee=ignore
ithax-ml split customers
ithax-ml train logistic
ithax-ml train lightgbm
ithax-ml compare 1 2
ithax-ml evaluate 1
```

| Command | What it does |
| --- | --- |
| `practice` | makes the project `practice`, with made-up customers and orders |
| `overview` | says what stands out in the table |
| `roles` | says what to predict, which column names the row, and what to leave out |
| `split` | locks 600 of the 3,000 rows away as test rows |
| `train` | trains a model; the runs get the numbers 1 and 2 |
| `compare` | puts the runs side by side |
| `evaluate` | scores run 1 on the test rows. Do this once, at the end |

`compare` answers in one line for each run:

```
0001  Ithax-ML - Logistic regression       log_loss 0.3422 ± 0.018
0002  LightGBM - Gradient-boosted trees    log_loss 0.3567 ± 0.012  difference +0.01449, better in 1 of 5, within noise
```

For your own file, begin with these instead of `practice`:

```
ithax-ml create shop --task classification
cd shop
ithax-ml add customers.csv
```

`--task` is `classification`, `regression`, `forecasting`, `survival` or `analysis`. Leave it out for `analysis`: questions, charts and tests without a model.

## Which command?

| To | Commands |
| --- | --- |
| look | `tables`, `overview`, `profile`, `about`, `chart`, `query` |
| bring in and clean | `add`, `connect`, `clean`, `types`, `names`, `blanks`, `rules` |
| put together | `combine`, `reshape`, `query --save` |
| test | `test`, `describe`, `survival` |
| predict | `roles`, `split`, `train`, `compare`, `explain`, `evaluate` |
| use a model | `model`, `score`, `serve`, `stream`, `live` |
| repeat | `refresh`, `pipeline`, `again` |
| pass on | `report`, `export`, `save` |
| look after the project | `log`, `space`, `rename`, `delete` |

`ithax-ml --help` lists them all, and `ithax-ml train --help` explains one.

## Rules for every command

- **The project is the folder you are in.** From elsewhere, add `-p path/to/project` after the command: `ithax-ml runs -p my-projects/shop`.
- **Names with spaces or signs** go in quotes: `"Total due"`, `"amount=Amount due"`, `"day=24 months"`.
- **Looking changes nothing.** `clean`, `combine`, `reshape` and `change` only show what would happen, until you add `--save` or name a fix.
- **Runs** can be written `1` or `0001`. A registered model is `churn@2`, and the one in use `churn@production`.
- **Nothing of yours is overwritten by accident.** A command writes over a file that Ithax-ML made before. For any other file, add `--replace`.
- **Ctrl+C** stops a command. In a search for settings, the first Ctrl+C keeps the best model so far, and the second stops at once.

## Put a result into the report

Add `--add` to a test, `describe`, `importance` or `chart`:

```
ithax-ml test groups customers monthly_fee left --add
ithax-ml chart customers --across city --up monthly_fee --add
```

`ithax-ml report` lists what it holds. The report can work these out again with newer rows, as with results you add in the browser.

## In a script

**Results and messages are apart.** Results go to standard output, progress and errors to standard error. So a file gets only the result:

```
ithax-ml compare 1 2 --json > comparison.json
```

**`--json`** prints the full result, always as JSON. An error is JSON too, with `error`, `code` and `details`, also for a mistyped command.

```
ithax-ml runs --json | jq -r '.[].id'
```

**`-`** reads a query from standard input: `ithax-ml query - < sales.sql`.

**The exit code** says how it went:

| Code | Means | What to do |
| --- | --- | --- |
| 0 | done | |
| 1 | unexpected problem | [report it](../help.md) |
| 2 | wrong usage | read the message, or `--help` |
| 3 | the data doesn't fit, or a table, column or file isn't there | correct the file or the name |
| 4 | a check failed, such as before going live, or the version was taken out of use | read which one |
| 5 | alert: drift, or a pipeline that is late or failed | look at the model or the pipeline |
| 6 | a model file is damaged, changed or not allowed to run its code | get it again, or allow the code |
| 7 | out of memory | take fewer rows or columns, or close other programs |
| 8 | the project is busy, a name is taken, another version went live meanwhile, or test rows are in the way | read the message, then try again |
| 9 | a file, server, port or password couldn't be used, or the disk is full | read which one, then try again |
| 130 | you stopped it with Ctrl+C | |

On Linux and Macs:

```sh
cd /home/ann/my-projects/shop
ithax-ml score --model churn@production --in new.csv --out scored.csv
case $? in
  0) echo "Done" ;;
  3) echo "new.csv does not fit" ;;
  *) echo "Read the message above" ;;
esac
```

In PowerShell, the code is in `$LASTEXITCODE`.

## Every night

For a table, let the app write the schedule: [a pipeline on a schedule](../data/pipelines.md#every-night). For a model, see [every month, by itself](../use/watch.md#every-month-by-itself).

If you write it yourself, for cron or the Windows Task Scheduler:

- Write full paths, also for `ithax-ml`, because a schedule starts in another folder.
- Add `--run-key 2026-12-24` to `score`, so a job that runs twice writes its answers once.
- Keep passwords out of the command. [Where they go](../data/databases.md#passwords)

## Good to know

- Commands stop when the computer's memory is three quarters full, before other programs suffer. `ui`, `mcp`, `serve` and `stream` have no such limit.
- `ithax-ml gpu` tests whether models can train on your graphics card.
- The older name `lowcodeml` still works as a command.

To let an assistant type for you, see [AI assistants (MCP)](../assistants.md). In your own Python code, use the [library](../reference/python.md).
