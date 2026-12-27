# Scores

The first score in the list is used unless you choose another, with `metric=` or "Choose by". Every run is scored with all of them, so you can rank by another one later. `ithax-ml metric list` shows them all.

| You predict | Scores |
| --- | --- |
| yes or no, from the chance | `log_loss`, `roc_auc`, `pr_auc`, `brier` |
| yes or no, from the answer | `accuracy`, `balanced_accuracy`, `precision`, `recall`, `specificity`, `f1`, `f2`, `f05`, `mcc`, `kappa` |
| 3 or more classes | `log_loss`, `roc_auc_macro`, `accuracy`, `balanced_accuracy`, `f1_macro`, `f1_weighted`, `f1_micro`, `precision_macro`, `recall_macro`, `top_2_accuracy`, `top_3_accuracy`, `top_5_accuracy`, `mcc`, `kappa`, `brier` |
| a number | `rmse`, `mae`, `median_ae`, `max_error`, `mape`, `r2`, `rmsle`, `quantile_10`, `quantile_90`, `poisson`, `tweedie` |
| the next periods | `mae`, `rmse`, `wape`, `smape`, `mase`, `bias`, `quantile_10`, `quantile_90` |
| groups | `silhouette`, `davies_bouldin`, `calinski_harabasz`, and `bic` for a Gaussian mixture |

A score is left out where it has no meaning: `mape` when a real value is 0, `poisson` and `tweedie` when one is below 0.

## Let the model learn for the score

Choosing a score only picks the best run. Some models can also learn for it, and the form offers that with "Use it":

```python
p.train(
    "lightgbm", metric="quantile_90", params={"objective": "quantile", "quantile": 0.9}
)  # 9 in 10 stay below
p.train("quantile", params={"quantile": 0.5})  # a straight line through the middle, ignores outliers
p.train(
    "glm", metric="poisson", params={"family": "poisson"}
)  # counts, or "tweedie" for amounts with many zeros
p.train("logistic", metric="recall", params={"class_weight": "balanced"})  # a rare outcome counts more
```

## Chances after weights

With `class_weight`, a model learns as if the rare outcome were common, and its chances come out far too high. They are corrected afterwards, so 30% again means 30 of 100 cases. The answer is then yes from where the weights balance: with 6% yes and balanced weights, from 6%. The run says from which chance. `calibrate="no"` leaves the chances as they are, and `"yes"` also corrects models without weights and those with three or more outcomes. Training takes up to six times as long. In the browser it is "Correct the chances" under More.

With a column of weights, such as survey weights, trees and networks follow the weights only in part. When the rows of one outcome weigh more than those of another, their chances are corrected in the same way. Before, a random forest said 7% on average where 3.6% was right.

## Made-up rows (SMOTE)

Instead of weights, a model can learn from invented rows of the rare outcome, each between a real one and one of its nearest neighbours:

```python
p.train(
    "lightgbm", smote=True, beside=["weights"]
)  # as many as of the most common outcome, and once with weights
p.train("lightgbm", smote={"neighbours": 5, "share": 0.5})  # half as many
```

It is off, and weights stay the advice: in studies made-up rows seldom ranked cases better, and they bend the chances, which are then corrected as above. The rows are made from the training part of each fold alone. Validation and test rows are always real, and so are the rows that say when to stop and how to correct the chances. Whole numbers stay whole, labels take the most frequent one among the neighbours, and with the use Group a neighbour is always somebody else. The run says how many rows were made up. It cannot be combined with `class_weight` or with a stack. In the browser it is an answer to "How much outcomes count", and on the command line `ithax-ml train lightgbm --smote 50% --beside weights`.

## Average of several models

One LightGBM or XGBoost model depends a little on luck, because each tree draws its own rows and columns. An average of several, each with another seed, depends on it less:

```python
p.train("lightgbm", params={"subsample": 0.8, "colsample_bytree": 0.8}, seeds=10)
```

This helps most with a rare outcome, and takes ten times as long. The models are averaged on the scale on which their trees add up, so the reasons for an answer still add up too. All of them are saved in the run, and scoring, HTTP, streams and the export use them together. Each one finds its own number of trees, and the chances of the average are corrected, not those of each model. A search or a grid tries its trials with one seed each and averages only the best one. Models only differ when each tree gets a part of the rows or columns, so set `subsample` and `colsample_bytree` to 0.8. Otherwise all models are the same: only one is kept, and the run says so. The browser fills in both when they are 1. Other kinds of models, stacks, survival and forecasts refuse it. In the browser it is "Average several models" on the Model page, and on the command line `ithax-ml train lightgbm --seeds 10`.

## One direction per column

When you know that a higher price never sells more, say so, and the model cannot learn the opposite from chance:

```python
p.train("lightgbm", directions={"price": "down", "stock": "up"})
```

While all other inputs stay the same, the answer then never moves the other way as the column grows. A blank is not part of that promise, and when blanks of another column are estimated from this one, rows with such a blank are not either; the run then says so. A column with a direction is never left out as a copy of another. In a random forest each split then chooses from all columns. It works with LightGBM, XGBoost and the random forest, for numbers and for two outcomes. Boosted trees usually lose less by a direction than a forest. With LightGBM it does not work when the model aims for the middle, for errors in percent or for a level; XGBoost can do that. A column with a direction cannot be put in groups or become part of a product, a component or a group of rows. In the browser it is "One direction per column" on the Model page, and on the command line `--direction price=down`.

A column cannot be given a weight: trees only ask "above or below", so it would change almost nothing. Leave a column out, give it a direction, or weigh rows.

## Choose where yes begins

With `threshold="best"`, the model says yes from the chance where the chosen score is best on validation rows. The run shows the score for every threshold.

## When yes is rare

Below 5% yes, the app says so, because a model that always says no then looks good by accuracy. Say how many rows you can handle, such as 20 calls for every 1,000 customers:

```python
run = p.train("lightgbm", metric="pr_auc", handle="20/1000")  # yes for the 2% with the highest chances
p.limit(run, handle="50/1000")  # what 5% would find, without training again
```

The run says what that brings: "You would handle 80 of 4,000 rows, find 5 of the 50 with "yes", and 75 would be false alarms." On its page, "Rows you can handle" tries other numbers, and the table and two curves follow: how much is found for the work, and how pure the top of the list is. "Use this limit…" fills in the form for a new run, because a finished run never changes. The numbers come from validation rows, so new rows vary, more so when fewer than 50 rows have a yes. In use, "Models in use" compares how often the model said yes with what you planned. On the command line: `ithax-ml train lightgbm --handle 20/1000` and `ithax-ml limit 3 --handle 50/1000`.

## Rows that stand for more than one

In a survey a row can stand for 10 people and another for 200. Say so with the role `weight`, or in the browser in the second step of "Change target or columns…":

```python
p.roles("people", bought="target", survey_weight="weight")
p.split("people")
run = p.train("logistic")
p.train("logistic", learn_weight=False)  # learn without, to compare: the scores still use the weights
```

The model then answers for the population and not for the sample, and the run says what the weights change: "Log loss 0.12 with the weights in 'survey_weight'; 1.08 if every row counts the same. 2,009 rows, about as precise as 1,259 equal ones." Only proportions matter, so 1 and 20 are the same as 0.1 and 2. New rows need no weight; if a file has the column, drift and live use count by it. Weights are for how many cases a row stands for, not for how important it is. Trees and above all random forests hold on to uneven weights less well than a logistic regression, so compare the average chance with what you know. An own score in Python gets the weights as an argument `weight`; without one it cannot decide. Weights do not say how a survey chose its areas: give rows of one household or area the role `group`. Groups with k-means count rows by the weight too: shares and averages are then those of the population. A Gaussian mixture and the methods for unusual rows cannot, and say so; `learn_weight=False`, or `--no-weight`, goes on without. Forecasts and time until something happens refuse weights, and tests on Explore ignore them and say so. On the command line: `ithax-ml roles people survey_weight=weight` and `ithax-ml train logistic --no-weight`.

## Each ID counts once

One patient with 500 rows would count as much as 100 patients with 5. When the table has a column with the use Group, a ready choice stands beside the weight columns: each ID counts once, so a row weighs 1 divided by the rows of its ID. The app offers it when a few IDs have most of the rows. The model and its scores then tell about patients, and not about rows. The share set aside for the test is then a share of the patients too. A row without an ID counts as one of its own.

```python
p.roles("visits", sick="target", patient="group", each_id_once=True)
```

On the command line: `ithax-ml roles visits patient=group --each-id-once`, and `--no-each-id-once` to take it back. Rows to be predicted need no ID; if a file has one, drift counts each ID once too.

## Make your own score

There are three ways, and you pick one. In the browser: "Make your own score…" on the Model page. It shows what your latest run would get before you keep it.

```python
p.add_metric("Cost 5:1", costs={"missed": 5, "false_alarm": 1})  # what mistakes cost, no code
p.add_metric("Mostly within", formula="quantile(abs(actual - predicted), 0.9)")  # a formula, no code
p.add_metric("Money lost", function="money_lost", allow_code=True)  # a function in metrics.py
p.train("lightgbm", metric="Cost 5:1", threshold="best")
```

- *Costs.* Yes or no: `missed`, `false_alarm`, and `found` and `cleared` if right answers cost or earn something. Classes: `{"classes": {"gold": 9}, "pairs": {"gold": {"silver": 2}}}`. Numbers and forecasts: `too_low` and `too_high` for each unit. The score is the average cost of a row.
- *Formula.* It can use `actual` and `predicted`, and `chance` for classes. A formula about single rows is averaged. It cannot use other columns of the table.
- *Python.* Put a `metrics.py` in the project folder. A function gets the real and the predicted values as NumPy arrays and gives one number.

On the command line:

```
ithax-ml metric add "Cost 5:1" --missed 5 --false-alarm 1
ithax-ml train lightgbm --metric "Cost 5:1" --threshold best
ithax-ml metric code     # read metrics.py
ithax-ml metric allow    # then let it run
```

Your own score works wherever a score does: choosing, tuning, comparing, stacks, forecasts, the test rows and exports. Runs from before get it too, without training again. A run keeps the meaning a score had when it was trained, and runs with different meanings are never ranked together.

## Python scores run on your computer

`metrics.py` can do anything you can do, so it only runs after you allowed that exact file on this computer. A project from someone else, or a changed file, asks again. An assistant has to show you the code first. Registered models, the HTTP service and the stream never run it. An export contains a copy, because it repeats the scores: read it like any program you get.

## Your own code

Put functions in `steps.py` in the project folder and call them with `{"op": "python", "function": "my_step"}`. A function gets a polars table and must return the same rows in the same order. It is a program, so it only runs after you allowed that exact file on this computer: the browser shows it and asks, or use `ithax-ml code show` and `ithax-ml code allow`, or `p.allow_code()`. You are asked once. A changed file, or a project from someone else, asks again. Runs and models keep a copy of the file, and the copy needs no new yes as long as it is the same.

## Hand it over

`ithax-ml export 1 --out folder` writes a small Python project that repeats the run without Ithax-ML. With `--score-table new` it also repeats the prediction file byte for byte. That promise holds for the same package versions, operating system and processor type. Elsewhere, scores agree within 1e-9.
