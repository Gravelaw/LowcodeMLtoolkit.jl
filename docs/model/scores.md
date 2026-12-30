# Scores (metrics)

A score says how good a model is. Choose it under **Choose by**, or with `--metric`. Every run is scored with all of them, so you can rank by another one later.

| You predict | Start with | Also |
| --- | --- | --- |
| yes or no | `log_loss` for good chances, `roc_auc` for a good order | `pr_auc`, `brier`, `accuracy`, `balanced_accuracy`, `precision`, `recall`, `specificity`, `f1`, `f2`, `f05`, `mcc`, `kappa` |
| 3 or more classes | `log_loss`, `f1_macro` | `roc_auc_macro`, `accuracy`, `balanced_accuracy`, `f1_weighted`, `top_2_accuracy`, `brier`, `mcc` |
| a number | `rmse` for the average, `mae` for the middle | `median_ae`, `max_error`, `mape`, `r2`, `rmsle`, `quantile_90`, `poisson`, `tweedie` |
| the next periods | `mae`, `mase` | `rmse`, `wape`, `smape`, `bias`, `quantile_90` |
| an order within lists | `ndcg` | `first_right`, `hit_rate`, with `--within` and `--top`: see [Put rows in order](train.md#put-rows-in-order) |
| groups | `silhouette` | `davies_bouldin`, `calinski_harabasz`, `bic` |

`ithax-ml metric list` shows all that fit your project.

## Let the model learn for the score

Choosing a score only picks the best run. Some models can also learn for it. The form offers that with **Use it**:

```python
p.train("lightgbm", metric="quantile_90", params={"objective": "quantile", "quantile": 0.9})
p.train("glm", metric="poisson", params={"family": "poisson"})  # counts
p.train("glm", metric="tweedie", params={"family": "tweedie"})  # amounts with many zeros
```

## When yes is rare

A model that always says no looks good by accuracy. Say how many rows you can handle instead, such as 20 calls for every 1,000 customers:

```
ithax-ml train lightgbm --metric pr_auc --handle 20/1000
ithax-ml limit 3 --handle 50/1000
```

The run says what that brings: "You would handle 80 of 4,000 rows, find 5 of the 50 with yes, and 75 would be false alarms."

Under **How much outcomes count** you can also make the rare outcome count more (`class_weight=balanced`) or add made-up rows (`--smote`). Try weights first: made-up rows seldom help. Both make chances too high, so the app corrects them afterwards.

The app says yes from a chance of 50%. `--threshold best_f1` moves that to where F1 is best. With a score of yes and no, such as `f1`, `mcc` or your own costs, `--threshold best` does the same for that score.

## Make your own score

Press **Make your own score…**, or:

```
ithax-ml metric add "Cost 5:1" --missed 5 --false-alarm 1
ithax-ml train lightgbm --metric "Cost 5:1" --threshold best
```

```python
p.add_metric("Cost 5:1", costs={"missed": 5, "false_alarm": 1})
p.add_metric("Mostly within", formula="quantile(abs(actual - predicted), 0.9)")
p.add_metric("Money lost", function="money_lost", allow_code=True)  # from metrics.py in the project
```

- **Costs** can be `missed`, `false_alarm`, `found` and `cleared`, or `too_low` and `too_high` for numbers.
- **A formula** uses `actual`, `predicted` and, for classes, `chance`.
- **A Python function** gets the real and predicted values as arrays and returns one number.

With three or more classes, costs are a table of what each wrong answer costs. `--threshold cheapest` then gives the answer with the lowest expected cost, which can differ from the most likely class.

Runs from before get the new score too, without training again.

## Your own Python code

`metrics.py` holds scores. `steps.py` holds cleaning steps, called with `{"op": "python", "function": "my_step"}`; a function gets a polars table and returns the same rows in the same order.

Such a file can do anything on your computer, so it only runs after you allow it. A changed file, or a project from somebody else, asks again.

```
ithax-ml code show metrics.py
ithax-ml code allow metrics.py
```
