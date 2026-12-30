# Find good settings

1. On **Model**, choose **Find the best model**. Or choose one model and, under **Settings**, **Search for good ones**.
2. Press **Train**. The usual settings are tried first, and each round learns from the ones before.
3. Read how much of the best score is [luck](#how-much-of-the-best-score-is-luck).

```
ithax-ml train auto --minutes 10                                      # which kind of model?
ithax-ml train lightgbm --search --trials 40                          # which settings?
ithax-ml train lightgbm --search --range num_leaves=8..64             # only this one
ithax-ml train logistic --grid C=0.1,1 --grid prep.outliers=keep,iqr  # every combination
```

```python
t = p.tune("lightgbm", trials=40, minutes=10)
t["tuning"]["said"]  # what it gained, and whether that can be chance
p.tune(models=["logistic", "lightgbm"], stack=True)
```

The ranges follow your table. A small one gets simpler trees and more room for the `svm`, one with over 100 columns gets smaller shares of columns, and one with over 100,000 rows gets larger leaves. **Where to look** shows them, and you can change each one.

A search runs 40 trials unless you say otherwise, and at most 200. A search is no substitute for better columns or more rows.

## How much of the best score is luck?

The more trials, the luckier the best one. So the app works out what to expect: "Best of 40 trials: log loss 0.617. Expect about 0.633 on new rows". The locked [test rows](test-rows.md#use-the-test-rows-once) give the final answer.

If the best value lies at the edge of its range, the run says so. Widen the range under **Where to look** and search again.

## Stop and go on

**Finish now, keep the best** ends a search early. On the command line, press Ctrl+C once; a second time stops at once.

To try more later, press **Continue this search…**, or:

```
ithax-ml train --continue 12 --trials 20
```

A new search can begin where an earlier run was good, also with another table of the same project. The five best settings of that run come right after the usual ones:

```
ithax-ml train lightgbm --search --start-from 12
```

## Weigh score against speed

**Score and speed** shows every trial by its seconds. If one is nearly as good and much faster, take that one: **Train trial 7**, or `ithax-ml train --from-trial 12:7`.

To have it taken by itself, choose **The fastest one that is about as good** under **More limits**:

```
ithax-ml train lightgbm --search --prefer fast
```

About as good means within one standard error of the best score over the [folds](../start/first-project.md#3-set-test-rows-aside), in less than half the time. It needs 3 folds. Seconds differ, so another computer may choose another trial.

## Put the best trials together

```
ithax-ml train xgboost --search --together 5
```

The five best trials also answer as one, each with a learned share. The mix is only kept if it scores better. It's slower to train, to answer and to explain, so look at the gain first. The trials must prepare the columns alike, so fewer may join.

## Save time

- `--no-better 30` ends the search after 30 trials without a better one. On the page it stands under **More limits**. It can miss a late find.
- `--trial-seconds 60` stops any trial that takes longer.
- `--stop-weak` scores every combination of a grid on one [fold](../start/first-project.md#3-set-test-rows-aside), and only the best third goes on. It needs 10,000 training rows. Leave it off for a last, careful comparison.
