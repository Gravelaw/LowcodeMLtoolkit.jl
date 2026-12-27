# Ithax-ML

A local workbench for tabular data. You go from a data file to an answer, a tested model or a prediction file, on your own machine.

There is one Python package. The browser workbench, the command line, the Python API and the server for AI assistants all use the same engine, so they give the same results. Nothing is sent anywhere, unless you connect an [AI assistant](#ai-assistants) yourself.

It is for:

- **Data analysts** who want to summarize a file and explain why a number changed.
- **Statistics teams** who want tests with effect sizes, intervals, checks and code to repeat them.
- **Data scientists** who want models that cannot see the test rows by accident, and an export that runs without this tool.
- **MLOps and data engineers** who want versioned models, data contracts, batch scoring, a small HTTP service, drift checks and lineage.

## Install

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.11 or newer if you do not have it.

```
git clone https://github.com/Gravelaw/LowcodeMLtoolkit.jl
uv tool install ./LowcodeMLtoolkit.jl
ithax-ml --version
```

The app was called lowcodeml before. Projects, saved models and `.lcml` files from then open as they are, and the `lowcodeml` command still works. In Python the package keeps its name: `import lowcodeml`. If you installed the app under the old name, pull the newest code and run `uv tool install --reinstall ./LowcodeMLtoolkit.jl` once to get the `ithax-ml` command. Name your extras again, such as `"./LowcodeMLtoolkit.jl[gpu,mcp]"`.

To train on an NVIDIA GPU with XGBoost, install the extra: `uv tool install "./LowcodeMLtoolkit.jl[gpu]"`. Then run `ithax-ml gpu`. It does a small real fit and tells you if the GPU was used. With the setting `device: auto`, XGBoost uses the GPU from about 100,000 rows to learn from, because the CPU is faster on smaller tables.

To train neural networks that you draw yourself, install the extra `networks`, which brings PyTorch: `uv tool install --torch-backend auto "./LowcodeMLtoolkit.jl[networks]"`. `--torch-backend auto` makes uv choose the build that fits your graphics card, or the smaller one for the processor. Drawing and checking networks, and predicting with a trained one, work without PyTorch.

## Five-minute start: command line

Without a file at hand, `ithax-ml practice` makes a project of made-up customers. In the browser, press "Try it with practice data". With a file, here the passengers of the Titanic:

```
curl -LO https://raw.githubusercontent.com/datasciencedojo/datasets/master/titanic.csv
ithax-ml create titanic --task classification
cd titanic

ithax-ml add ../titanic.csv --name passengers
ithax-ml types passengers Pclass=category
ithax-ml roles passengers Survived=target PassengerId=id
ithax-ml profile passengers

ithax-ml split passengers
ithax-ml train logistic
ithax-ml train lightgbm --grid max_depth=2,4
ithax-ml compare 1 2
```

The models are linear, ridge and logistic regression, random forest, support vector machine, neural network, boosted trees (LightGBM, XGBoost), and a stack that combines the ones you pick. You can also [draw a neural network yourself](docs/guide.md#draw-a-neural-network): blocks on a canvas, connected with arrows.

Not sure which model or settings to take? `ithax-ml train auto --minutes 10` searches over the kinds of models and their settings, and says what it gained.

`split` sets 20% of the rows aside. Training and tuning never open them. `compare` tells you if the difference between two models is larger than the noise:

```
0001  Logistic regression                  log_loss 0.4661 ± 0.068
0002  LightGBM (gradient-boosted trees)    log_loss 0.425 ± 0.079   difference -0.041, better in 4 of 5, within noise
```

Now use the test rows once, then score a file and export the run:

```
ithax-ml evaluate 1
ithax-ml score --run 1 --in ../titanic.csv --out ../predictions.csv
ithax-ml export 1 --out ../export-1
cd ../export-1 && uv run run.py
```

The last command repeats the run in a clean environment without Ithax-ML. It ends with exit code 0 only if every score matches.

## Five-minute start: Python

```python
import lowcodeml as lc

p = lc.create("titanic-py", task="classification")
p.add("titanic.csv", "passengers")
p.types("passengers", Pclass="category")
p.roles("passengers", Survived="target", PassengerId="id")

print(p.relate("passengers", "Sex", "Survived")["sentence"])

p.split("passengers")
run = p.train("logistic")
print(run["summary"]["roc_auc"])
print(p.final_evaluation(run)["scores"]["roc_auc"])
p.predict(run, "titanic.csv", "predictions-py.csv")
```

## Add several files

In the browser, press "Add data…" and choose, drop or tick as many files as you like. Each becomes a table, and you see how far it is. If the files have the same columns, one more click puts them under each other.

```
ithax-ml add tracking_2023.csv tracking_2024.csv players.csv
```

## Combine tables

No SQL needed. In the browser, open Data and then "Combine tables". You can add columns from another table, or put tables under each other, such as one file per year. A diagram shows the tables as boxes: drag a line between the columns that hold the same thing, also for several tables at once. The page suggests the columns that belong together, shows how many rows find a match, and shows the result for rows that you choose before you save anything.

```
ithax-ml combine players tracking_2023 tracking_2024
ithax-ml combine players tracking_2023 tracking_2024 --save season
ithax-ml combine tracking_2023 tracking_2024 --stack --save tracking
```

Tables that were recorded at different moments, such as a log per second and laboratory results now and then, are [matched by ID and time](docs/guide.md#match-by-time): each row gets the last result of its own product or patient that was known by then.

If several rows belong to one player, they are summarized first, so no player is repeated. In Python, use `p.combine(...)` and `p.stack(...)`.

## SQL

Query the tables of a project with SQL. [DuckDB](https://duckdb.org) runs it inside the tool, so there is no database to set up.

```
ithax-ml query "SELECT Pclass, count(*) AS people, avg(Fare) AS fare FROM passengers GROUP BY ALL ORDER BY ALL"
ithax-ml query "SELECT * FROM passengers WHERE Age < 18" --save children
```

`--save` keeps the result as a table you can chart, test and train on. In Python, use `p.query(...)` and `p.save_query(...)`. In the browser, open Data and then "Query with SQL": choose tables, columns, summaries and conditions from lists and the page writes the query, or type it yourself with suggestions. Test rows stay locked in SQL too.

## Forecasting

Give a column the role `time` and forecast what follows, for one series or many.

```
ithax-ml create demand --task forecasting
cd demand
ithax-ml add ../sales.csv --name sales
ithax-ml roles sales units=target day=time shop=group
ithax-ml split sales --horizon 8 --every week --combine sum
ithax-ml train ets
ithax-ml score --run 1 --in ../sales.csv --out ../next-8-weeks.csv
```

Every model is tested on past windows and compared with the best of a few simple guesses, such as the last season. Smoothing, ARIMA, boosted trees and their average are there to choose from, and promotions, prices and holidays that you know in advance can go in. The [guide](docs/guide.md#forecasting) has the details.

## Groups and unusual rows

Neither needs a column to predict, and both work in any project.

```
ithax-ml groups passengers
ithax-ml unusual passengers --handle 20/1000 --save "odd passengers"
```

`groups` puts similar rows together and says what sets each group apart. It also tells you when the groups are no clearer than in shuffled data. `unusual` flags as many rows as you can check and names the columns that make each one stand out. Both results can score new rows, be registered, served and exported like a model. In the browser they are two questions on Explore.

## Browser workbench

```
ithax-ml ui my-projects
```

There are five pages: Data, Explore, Model, Deploy and Report. `my-projects` is an existing folder that holds your projects. The command prints an address with a private token and opens it. The workbench only listens on your own computer. To open data files from another folder, add `--root path/to/folder`.

If you run it in Linux on Windows (WSL), keep `my-projects` in a Linux folder such as `~/my-projects`, not under `/mnt/c` or `/mnt/d`. Linux reads Windows drives slowly. Your data files can stay where they are, because the import copies them.

## AI assistants

Claude and other apps that speak [MCP](https://modelcontextprotocol.io) can do the work for you: "Import sales.csv, tell me why March was lower, then forecast eight weeks."

```
uv tool install "./LowcodeMLtoolkit.jl[mcp]"
ithax-ml mcp my-projects --setup
```

The second command prints what to paste into Claude Code, Claude Desktop or another app. The assistant uses the same engine and the same project folders, so you can follow along in the workbench. You are asked before it opens or unlocks the test rows, changes the live model, or removes or replaces a table.

**The results an assistant asks for, rows included, go to the company that runs it.** Connect it only to data that may leave your computer. With "Results only", the setting at the start, it gets totals, averages and middle values, but no names and no rows, once you ticked the columns that name people. Two answers together can still show the number of one person. A table with a column for each person is not protected. That setting and the questions hold only for a chat that lists `ithax-ml` among its tools. An assistant that may run commands or open files on your computer can go around them. The [guide](docs/guide.md#ai-assistants) has the details.

## Limits

- A target is a number or a label with 2 to 100 classes. A row belongs to exactly one class.
- Data must fit in memory. The design size is 10 million rows by 50 columns.
- In "Combine tables", values between two results are not estimated. A row gets a value that was measured, or stays blank.
- There are no user accounts. One person uses one project at a time.

## More

- [Guide by role](docs/guide.md)
- [Contributing](CONTRIBUTING.md)

Licence: GPL-3.0. See [LICENSE](LICENSE). The font of the workbench, Hanken Grotesk, has the [Open Font License](src/lowcodeml/ui/fonts/OFL.txt).
