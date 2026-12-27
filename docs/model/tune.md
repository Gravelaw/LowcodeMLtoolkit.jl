# Find good settings

Let the app search for settings, or for the best kind of model.

## Let the app find good settings

Without a grid, `tune` searches by itself. The usual settings come first, and each round of trials learns from the ones before:

```python
t = p.tune("lightgbm", trials=40, minutes=10)
t["tuning"]["said"]  # what it gained over the usual settings, and whether that can be chance
p.usual_space("lightgbm")  # where each setting is looked for
p.tune("lightgbm", space={"num_leaves": {"from": 8, "to": 64}, "prep.outliers": ["keep", "iqr"]})
```

`space` names the only settings to try, each with a range or a list of values. The search ends at the first limit it reaches: at most 200 trials, 40 if you say nothing. The number of cores does not change what is found, unless `minutes` ended the search. The minutes include training the best model on all rows: trials that still run when the time is up are stopped, and the run says how many. Only the first trial and the last training are finished however long they take, and the run says so when that took longer than the limit. `trial_seconds=60` stops any trial whose folds together take longer than that; the search then looks elsewhere. To be able to stop a trial, the app trains in processes of its own, which takes a few seconds to start. When the memory has no room for them, the run calls the limit approximate. Forecasts only start no new trial after the time.

## A tuning that was stopped

A tuning that was stopped keeps its finished trials. In the browser, the message and "Jobs" in the menu say how many there were, and "Use its settings" fills in the form with the best one. On the command line, the first Ctrl+C ends the search and keeps the best model so far; the second one stops at once. After that, or after a crash, `ithax-ml runs` names the file in the folder `searches` of the project with all finished trials.

## Go on with a search

A finished search, or one that was cut off, can try more: "Continue this search…" on the run, `p.tune(continue_from=12, trials=20)`, or `ithax-ml train --continue 12 --trials 20`. For one that was cut off, name its file; without a number of trials it does what was left. It learns from the old trials and ends as if there had been no break. Rows, columns, score and all other settings stay as they were; only the values to try can change (`space`). The best trial is trained once more: when it does not give its old score, because a package changed, the app refuses to mix old and new trials.

## Take one trial

A trial that is nearly as good and much faster, or easier to explain, can be the better choice, and the run names one when there is one. "Train trial 7" below the list of trials, `p.train(from_trial=(12, 7))` or `ithax-ml train --from-trial 12:7` makes it a run of its own.

## Let the app find the model

`p.tune()` tries several kinds of models. All start with their usual settings, and the weaker half drops out after each stage. `models=["logistic", "lightgbm"]` limits the kinds, and `stack=True` tries the best three together at the end. What to aim for and how much outcomes count are asked once for all kinds, such as `params={"class_weight": "balanced"}`. Kinds that cannot do it are left out, and the run says which. A setting for one kind has its name in front: `params={"lightgbm.learning_rate": 0.1}`, or `space={"lightgbm.num_leaves": {"from": 4, "to": 32}}`. On the Model page, open the kind under "Kinds of models".

## How much of the best score is luck?

The more trials, the luckier the best one, above all with a few hundred rows. So the app repeats the choice up to 500 times on rows drawn at random (whole groups, when the split keeps groups together), and scores each winner on the rows that were not drawn. The run then says, for example, "Best of 40 trials: log loss 0.617. Expect about 0.633 on new rows". Nothing is trained for it, and the winner stays the same. The gain over the usual settings is called clear only when it holds over the folds and over these draws. From 10,000 rows, luck hardly moves the score, so only the gain is checked, and a gain in ROC AUC is never called clear. There is no check for splits by time, forecasts, survival, fewer than five trials, or an own Python score that is too slow for it. The locked test rows still give the final answer.

## Save time on large grids

With `stop_weak=True`, every combination is scored on the first fold, and only the best third (at least three) goes on to the others:

```python
t = p.tune("lightgbm", {"num_leaves": [7, 15, 31], "learning_rate": [0.03, 0.1]}, stop_weak=True)
```

The combinations that stopped stay in the list with their score on the first fold. The setting needs at least 10,000 rows to learn from, 4 combinations and 3 folds. Otherwise all of them run to the end, and a note says so. A close second can be stopped by bad luck on one fold, so leave it off for a last, careful comparison. On the command line it is `--stop-weak`, in the browser "Save time" below the settings.

Finding groups and unusual rows takes `outliers`, `transform` and `bins`; the other new settings need a target.

Everything is learned again in every fold, so the scores stay honest. With few rows, selection can drop a weak but real column: compare with a run that keeps all of them.
