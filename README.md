# Ithax-ML

**From a data file to an answer, a tested model or a forecast, on your own computer.** No code needed, and nothing is sent anywhere unless you connect an AI assistant yourself.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Gravelaw/LowcodeMLtoolkit.jl/main/docs/images/model-dark.png">
  <img alt="The page Model: 2,400 rows to learn from, 600 locked test rows, and two trained models compared, with a note that their difference could be chance." src="https://raw.githubusercontent.com/Gravelaw/LowcodeMLtoolkit.jl/main/docs/images/model-light.png">
</picture>

This is a beta. It is tested on Windows and Linux, and new on Macs. Screens and commands may still change. Please [report what goes wrong](https://github.com/Gravelaw/LowcodeMLtoolkit.jl/issues).

**[Read the docs](https://gravelaw.github.io/LowcodeMLtoolkit.jl/)** for your first project, a way in for each role, and a short page for every task.

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), a small program that also brings Python.

```
uv tool install ithax-ml
ithax-ml ui
```

The second command opens the workbench in your browser, for the projects in the folder you are in. Press **Try it with practice data** to look around with made-up customers.

- **On a Mac**, boosted trees and forests also need `brew install libomp`.
- **On Windows**, a new computer may lack the [Visual C++ Redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe). The app says so when it needs it. Windows on ARM is not supported yet.
- **If you installed from GitHub before**, see the [changelog](https://github.com/Gravelaw/LowcodeMLtoolkit.jl/blob/main/CHANGELOG.md).

Update with `uv tool upgrade ithax-ml`. Your projects are ordinary folders and stay where they are.

## What you can do

- **Bring in data** from files, or copy tables from PostgreSQL, TimescaleDB, ClickHouse, Oracle, InfluxDB 3 and Delta Lake. Money, times of day and time zones stay exact.
- **Clean and combine** tables without SQL, or with one query over databases and the project. Every step can be seen, changed and undone.
- **Keep tables up to date** with a pipeline that runs by hand or on a schedule, and checks your rules first.
- **Ask questions**: what stands out, why a number changed, whether a difference is real. Tests come with effect sizes, ranges and checks.
- **Train and compare** linear models, forests, boosted trees (LightGBM, XGBoost, CatBoost) and more, or draw a neural network. Test rows are locked away first, and the app says when a difference could be chance.
- **Forecast** one series or many, or model the time until something happens.
- **Use the result**: predict a file, serve the model, watch whether new rows still look like the old ones, write a report, or export a project that runs without this app.

The browser, the command line, Python and the server for AI assistants use the same engine, so they give the same results.

## On the command line

```
ithax-ml practice
cd practice
ithax-ml roles customers left=target customer_id=id closing_fee=ignore
ithax-ml split customers
ithax-ml train logistic
ithax-ml train lightgbm
ithax-ml compare 1 2
```

`split` sets 20% of the rows aside, and training never opens them. `ithax-ml evaluate 1` scores them once, at the end.

## In Python

```python
import ithax_ml as ix

p = ix.create("titanic", task="classification")
p.add("titanic.csv", "passengers")
p.roles("passengers", Survived="target", PassengerId="id")
p.split("passengers")
run = p.train("logistic")
print(run["summary"]["roc_auc"])
```

## Optional parts

| Install | For |
| --- | --- |
| `uv tool install "ithax-ml[mcp]"` | Letting Claude or another assistant that speaks [MCP](https://modelcontextprotocol.io) work with your projects |
| `uv tool install "ithax-ml[postgres]"` | Copying tables from PostgreSQL or TimescaleDB, and keeping passwords in the password store of your system. For Oracle and Delta Lake: `oracle`, `delta` |
| `uv tool install "ithax-ml[catboost]"` | Training CatBoost models |
| `uv tool install "ithax-ml[pyod]"` | Four more ways to find unusual rows, from the library PyOD |
| `uv tool install --torch-backend auto "ithax-ml[networks]"` | Training neural networks that you draw |

Name several at once, such as `"ithax-ml[mcp,networks]"`. Installing again replaces the choice from before.

**What an AI assistant asks for goes to the company that runs it, rows included.** Connect it only to data that may leave your computer. With "Results only", the setting at the start, it gets totals, averages and middle values, but no names and no rows, once you ticked the columns that name people. Two answers together can still show the number of one person. A table with a column for each person is not protected. An assistant that may also run commands or open files on your computer can go around that setting. [More about assistants](https://github.com/Gravelaw/LowcodeMLtoolkit.jl/blob/main/docs/assistants.md)

## Limits

- A target is a number, or a label with 2 to 100 classes.
- Data must fit in memory. The app is designed for up to 10 million rows with 50 columns.
- One person uses a project at a time. There are no user accounts.

## More

- [Changelog](https://github.com/Gravelaw/LowcodeMLtoolkit.jl/blob/main/CHANGELOG.md)
- [Contributing](https://github.com/Gravelaw/LowcodeMLtoolkit.jl/blob/main/CONTRIBUTING.md)

Licence: [GPL-3.0](https://github.com/Gravelaw/LowcodeMLtoolkit.jl/blob/main/LICENSE). The font, Hanken Grotesk, has the Open Font License. The pretrained forecaster follows Amazon's Chronos, which has the Apache License 2.0.
