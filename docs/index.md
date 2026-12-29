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
| use what was known from the rows before | [Columns from earlier rows](data/earlier-rows.md) |
| know what is in a table, or why a number changed | [Ask a question](explore/questions.md) |
| know whether a difference is real | [Statistical tests](explore/tests.md) |
| predict something for new rows | [Train a model](model/train.md), then [predict](use/predict.md) |
| know what comes next month | [Forecasting](model/forecasting.md) |
| know how long until something happens | [Time until something happens](model/survival.md) |
| keep a model running and watch it | [Serve a model](use/serve.md), then [watch it](use/watch.md) |
| let Claude or another assistant do the steps | [AI assistants](assistants.md) |

Not sure where you fit? [Find your way by role](start/roles.md).

## What it takes care of

**Test rows stay locked.** Before a model learns, some rows are set aside. Charts, tests and training can't see them. You score them once, at the end, and the app writes down that you did.

**It says when a result could be chance.** Two models are compared on the same rows, with a range around the difference. If the range includes zero, the app says so.

**It asks before a mistake gets expensive.** A column that gives the answer away makes a model look perfect and fail later. The app points at such columns and asks what you know about them.

**You can see where every number came from.** Tables keep their steps, runs keep their settings, and a prediction file can be traced back to the rows its model learned from.

**You can leave.** A project is an ordinary folder. A model can be [exported](use/serve.md#as-a-python-project) as a Python project that runs without this app.

## One engine, four ways in

The browser, the [command line](reference/commands.md), [Python](reference/python.md) and the server for [AI assistants](assistants.md) use the same engine and the same project folder. Start in the browser, repeat it with a script, and the numbers are the same.
