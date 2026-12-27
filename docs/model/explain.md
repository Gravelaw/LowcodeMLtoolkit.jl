# Explain a model

See why a model says what it says, for one row and for all of them.

## Explain one prediction

The result starts at the same value for every row and lists how much each column pushed the prediction up or down (SHAP values).

```python
p.largest_errors(a)  # the rows worth explaining first
p.explain_row(a, id=12)  # or row=12, or table="new" for new rows
p.partial_dependence(a, "Age")  # the average prediction as one column changes
```

For two classes the pushes are in log-odds, because only there do they add up. With three or more classes, add `outcome="gold"` to choose the class (`--class gold` on the command line); the pushes are then scores against the average of all classes, so a chance can fall although its pushes add up to a gain, if another class gains more. Linear models compare a row with the average row. Boosted trees use the values that LightGBM or XGBoost compute. A random forest for two classes is explained in chances instead of log-odds. For an SVM with curves, a neural network, a stack and a random forest with three or more classes the values are estimated against 24 typical rows: they still add up exactly, but the credit of one column is approximate. Slow models get fewer sample rows, and the result says so. Locked test rows are not explained. All of this describes the model, not what causes the outcome, and columns that move together can share or swap credit. On the command line: `ithax-ml explain 1 --id 12` and `ithax-ml effect 1 Age`.

## Try a row by hand

Change values and see what the model says then, beside its first answer.

```python
p.try_row(a, {"Age": 70}, id=12)["said"]  # 'Chance of "yes": was 63%, now 41%.'
p.try_row(a, {"Age": None})  # from a typical row, with a blank age
```

On the command line: `ithax-ml try 1 --id 12 --set Age=70`. In the browser, choose "Or type a row" under "Why did one row get its prediction?", or "Type a row by hand" under "Rows" on Deploy. It starts from a typical row (the middle value or the most common label) or from a row the model learned from; a locked test row is refused. You are told when a value lies outside of everything the model has learned from, or when a label or a blank is new to it. This shows what the model says, not what would happen if you changed it. Nothing you type is kept, in no file and no log, unless you add the result to the report. A forecast needs a whole history, so it cannot be tried this way.

## Explain the whole model

```python
p.importance(a)  # three measures side by side: shuffled, average push, gain
p.explain_rows(a)  # how far each column pushes predictions, and which way
p.shap_values(a)  # one line per row and one column per input, as a polars table
```

The measures answer different questions. *Shuffled* is what the validation score loses without the column. *Push* is how far the column moves predictions, right or wrong. *Gain* is what the trees used while learning, and it favours columns with many different values. Two columns that say much the same hide each other when one is shuffled alone, so they are also shuffled together (`groups`). On the Model page, "Rows with the same reasons" is a clustermap of SHAP values. On the command line: `ithax-ml importance 1`, `ithax-ml explain 1`, and `ithax-ml explain 1 --out shap.csv` for all rows. In all of these, `churn@2` instead of a run number explains a registered model.
