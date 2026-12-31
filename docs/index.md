# From a data file to an answer you can defend

Ithax-ML cleans tables, answers questions about them, trains models and makes forecasts. It runs in your browser, on your own computer. You don't need to write code, and nothing is sent anywhere unless you connect an AI assistant yourself.

![The page Model: 2,400 rows to learn from, 600 locked test rows, and two trained models compared, with a note that their difference could be chance.](images/model-light.png)

```
uv tool install ithax-ml
ithax-ml ui
```

[Install it](start/install.md), then take fifteen minutes for [your first project](start/first-project.md). It uses made-up customers, so you need no file of your own.

This is a beta. It is tested on Windows and Linux, but screens and commands may still change.

## What do you want to do?

| I want to | Start here |
| --- | --- |
| get a messy file in order | [Add files](data/import.md), then [clean a table](data/clean.md) |
| put two tables together | [Combine tables](data/combine.md), or [match them by time](data/match-by-time.md) |
| turn a long log into one row per hour | [Summarize one table](data/summarize.md) |
| keep a table up to date | [Pipelines](data/pipelines.md), also from a [database](data/databases.md) |
| know what is in a table, or why a number changed | [Ask a question](explore/questions.md) |
| know whether a difference is real | [Statistical tests](explore/tests.md) |
| predict something for new rows | [Train a model](model/train.md), then [predict](use/predict.md) |
| know what comes next month | [Forecasting](model/forecasting.md) |
| know how long until something happens | [Time until something happens](model/survival.md) |
| keep a model running and watch it | [Serve a model](use/serve.md), then [watch it](use/watch.md) |
| work with commands and scripts | [The command line](start/command-line.md) |
| let Claude or another assistant do the steps | [AI assistants (MCP)](assistants.md) |

Not sure where you fit? [Find your way by role](start/roles.md).

## What it takes care of

- **Test rows stay locked.** Some rows are set aside before a model learns. Charts, tests and training can't see them. You score them once, at the end.
- **It says when a result could be chance.** Models are compared on the same rows, with a range around the difference.
- **It points at columns that give the answer away.** They make a model look perfect now and fail later.
- **Every number can be traced.** Tables keep their steps, runs their settings, and a prediction file leads back to the rows its model learned from.
- **You can leave.** A project is an ordinary folder, and a model can be [exported](use/serve.md#as-a-python-project) as a Python project that runs without this app.

The browser, the [command line](start/command-line.md), [Python](reference/python.md) and [AI assistants](assistants.md) use the same engine and the same folder, so they give the same numbers.
