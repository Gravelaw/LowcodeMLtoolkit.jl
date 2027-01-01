# Explain a model

See why a model says what it says. This describes the model, not what causes the outcome.

## The whole model

1. On **Model**, press the number of a run.
2. Read **What it relies on**: the columns, the most important first.
3. Press **What drives the predictions**. Every dot is a row. Right of the line, the column raised the prediction.

![What drives the predictions: contract and support_calls push the chance of leaving most.](../images/reasons-light.png)

```
ithax-ml importance 1
ithax-ml effect 1 Age
```

Three measures stand side by side:

| Measure | Says |
| --- | --- |
| Shuffled | how much worse the model gets without the column |
| Push | how far the column moves predictions, right or wrong |
| Gain | what the trees used while learning; favours columns with many values |

Two columns that say much the same hide each other when one is shuffled alone, so they are also shuffled together.

Each column is shuffled five times. When a model looks at more than 500 columns, each is shuffled once, and then the 500 that matter most five times more.

## One prediction

```
ithax-ml explain 1 --id 12
```

For a row number from `ithax-ml errors`, write `--row` instead of `--id`. The result starts at the same value for every row, and lists how much each column pushed the prediction up or down (SHAP values). For yes or no, the pushes are in log-odds, because only there do they add up. For some models, such as a stack, the credit of one column is an estimate; the result says so.

With three or more classes, choose one: `--class gold`. For a registered model, write `churn@2` in place of the run.

## Try a row by hand

In the browser, choose **Or type a row** under **Why did one row get its prediction?**. Change a value and see what the model says then: 'Chance of "yes": was 63%, now 41%.'

```
ithax-ml try 1 --id 12 --set Age=70
```

This shows what the model says, not what would happen if you changed it. The app warns you about values it has never learned from. Nothing you type is kept.

## In Python

```python
p.largest_errors(a)  # the rows worth explaining first
p.explain_row(a, id=12)
p.importance(a)
p.partial_dependence(a, "Age")
p.shap_values(a)  # one line per row, as a polars table
p.try_row(a, {"Age": 70}, id=12)["said"]
```
