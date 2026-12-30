# Train a model

After you [set test rows aside](test-rows.md), open **Model**, choose one and press **Train**. Start with a simple model, so you know what a complex one has to beat.

```python
import ithax_ml as ix

p = ix.create("model", task="classification")  # or "regression"
p.add("titanic.csv", "passengers")
p.roles("passengers", Survived="target", PassengerId="id")
p.split("passengers")

a = p.train("logistic")
b = p.train("lightgbm")
p.compare(a, b)
```

## Pick a model

| Name | Good for | Know this |
| --- | --- | --- |
| `logistic`, `linear`, `ridge` | a first model that can be read | sees only straight lines |
| `random_forest` | a sturdy model with little tuning | can't go beyond the values it saw |
| `lightgbm`, `xgboost` | larger tables with mixed columns | often the best single model |
| `catboost` | columns with labels, such as towns or products | an [optional part](../start/install.md#optional-parts); usually slower |
| `glm`, `quantile` | counts and amounts; a level such as 90% | straight lines too; see [Scores](scores.md#let-the-model-learn-for-the-score) |
| `svm` | smooth curves with a few thousand rows | at most 20,000 training rows, unless `kernel=linear` |
| `neural_network` | smooth curves with many rows | slightly different on another computer |
| `stack` | the last bit of accuracy | slow, and harder to explain |
| `custom_network` | [a network that you draw](networks.md) | needs PyTorch |

The app names a model by the library that trains it, then by its type: **LightGBM - Random forest**, **XGBoost - Gradient-boosted trees**, **CatBoost - Gradient-boosted trees**, **scikit-learn - Ridge regression**. **Ithax-ML** in front means that the app calculates the model with code of its own, such as logistic regression and Cox regression. A stack, an average and the simple guesses have no library in front. In commands and Python the short names of the table stay.

Not sure? [Let the app find the best one](tune.md).

Trees stop growing by themselves when left-out rows no longer improve. You can still set `n_estimators=200`.

## Settings of a model

The usual values are a good start. Under **Settings of this model** you can change them, and **Finer settings** holds the ones that few tables need.

**Drop columns that don't help.** `ridge` and `logistic` normally keep every column. With `l1_share` above 0 they leave weak ones out, and the run says which:

```
ithax-ml train logistic --param l1_share=1 --param C=0.1
```

A smaller `C`, or a larger `alpha` for `ridge`, drops more. Of two columns that say nearly the same, 1 keeps one by chance; 0.5 tends to keep both.

**Hold trees back.** If the training score is far better than the validation score, raise `min_split_gain` (LightGBM), `min_split_loss` or `min_child_weight` (XGBoost), or `reg_alpha` (both). `extra_trees=yes` splits a random forest at random places, which is steadier on noisy tables.

**A model you can read.** Boosted trees normally mix columns, so nobody can say what one column does. With **One curve per column** they don't, and the page of the run draws the whole model: what each value of each column adds to the answer.

```
ithax-ml train lightgbm --param curves=yes --param pairs=3
ithax-ml curves 1
```

It works for `lightgbm` and `xgboost`. It is often a little less exact than the same model without it, so compare the two. `pairs` lets up to that many pairs of columns act together, and only those that clearly do; each gets a picture of its own. The preparation can't mix columns then, for example by products or components.

## A range around a number

A model for numbers also says how far off it usually is: "240, between 205 and 280 (8 in 10)".

```
ithax-ml train lightgbm --answer-range 90
```

To write the range into a file, add `--output range` when you [predict](../use/predict.md). It needs at least 50 validation rows, and holds on average, not for each kind of row.

## Likely classes

With outcomes, a model can name every class that is still likely instead of only one. Choose it under **More**, **Likely classes**, or:

```
ithax-ml train lightgbm --answer-range 90
```

A row gets one class if the model is sure, and several if it isn't. They hold the real one for about 90% of the rows of each class, also of a rare one. **How many classes are likely?** shows how often the model is sure. With `--output range`, predictions get one more column, such as `medal_likely`: "gold, silver".

## Put rows in order

Some questions are about an order within a list: which horse of a race, which product of a search, which patient of a ward first. Open **Put rows in order within lists** and choose the column that names the list:

```
ithax-ml train lightgbm --within race --top 3
```

The run is then chosen by [scores for the order](scores.md), and a picture shows in how many lists a right row is among the first places, next to shuffled lists. Predictions get the place of each row in its list, 1 for the first. New rows need the column with the list too, and all rows of a list should be in one file.

Set the test rows aside by group, with the same column, so that each list stays whole.

Are whole lists high or low for reasons that no column tells, such as a wet day for all horses? For a number, learn only the differences:

```
ithax-ml train lightgbm --within race --target-scale lists
```

Then read the order of the answers, not their size. All kinds of models can do both, neural networks too.

## More than two classes

A target with 3 to 100 labels needs no extra setting. Each class gets its own probability. `accuracy` hides rare classes; `f1_macro` and `balanced_accuracy` count each class the same.

## Combine models

A stack averages the answers of several models, and learns how much each counts. Models of different kinds help each other most.

```
ithax-ml train stack --param models=logistic+random_forest+svm
```

**Is the stack better than its models?** shows whether the extra work pays. If the gain could be chance, use the best single model.

## Steadier models

**An average of several.** One boosted tree model depends a little on luck. `--seeds 10` averages ten, which helps most with a rare outcome and takes ten times as long. Set `subsample` and `colsample_bytree` to 0.8, or they hardly differ.

**One direction per column.** If a higher price never sells more, say so, and the model can't learn the opposite from chance: `--direction price=down`. Works with LightGBM, XGBoost, CatBoost and the random forest. For the middle, for small errors in percent or for a level it needs CatBoost, or XGBoost with Python 3.12 or newer.

## Rows that count more or less

**Survey weights.** If a row stands for many people, use its column as [Weight](test-rows.md#say-what-each-column-is-for). The model and its scores then describe the population, not the sample. Weights say how many cases a row stands for, not how important it is.

```
ithax-ml roles people survey_weight=weight
```

**One vote per person.** If some patients have 500 rows and others 5, let each patient count once:

```
ithax-ml roles visits patient=group --each-id-once
```

## A graphics card

XGBoost can train on an NVIDIA card. Check yours with a small real fit:

```
ithax-ml gpu
ithax-ml train xgboost --param device=auto
```

`auto` uses the card from about 100,000 training rows, because the processor is faster below that.

## Name runs and add notes

```
ithax-ml note 1 "Ask Ann first." --tag idea --star
ithax-ml runs --tag idea
```

In the browser, **Note…** on a run does the same. The note goes into the model card when you register the run.
