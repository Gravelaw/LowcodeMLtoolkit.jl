# Train a model

```python
import ithax_ml as ix

p = ix.create("model", task="classification")
p.add("titanic.csv", "passengers")
p.types("passengers", Pclass="category")
p.roles("passengers", Survived="target", PassengerId="id")
p.split("passengers")

a = p.train("logistic")
b = p.tune("lightgbm", {"max_depth": [2, 4]}, params={"n_estimators": 60})
p.compare(a, b)
```

## Pick a model

| Name | Good for | Know this |
| --- | --- | --- |
| `ridge`, `linear`, `logistic` | a first model that can be read | only sees curves and combinations that you add |
| `random_forest` | a sturdy model that needs little tuning | averages many trees, so it cannot go beyond the values it saw |
| `svm` | smooth curves with a few thousand rows | at most 20,000 training rows; `kernel=linear` has no limit |
| `neural_network` | smooth curves and combinations with many rows | stops by itself when left-out rows stop improving; another machine can give slightly different numbers |
| `lightgbm`, `xgboost` | larger tables with mixed columns | often the best single model; the number of trees is found by itself |
| `stack` | the last bit of accuracy | slow, and harder to explain |
| `custom_network` | a neural network that you draw yourself | needs PyTorch to train, see [Draw a neural network](networks.md) |

## Trees that stop by themselves

Too many trees learn the rows by heart, and small tables suffer most. So `n_estimators` is `auto`: a fifth of the training rows is left out, trees are added until those rows get no better for 50 rounds, and the model learns again from all training rows with the best number. The run says "Stopped at 48 trees" and draws the curve. The rows that give the score take no part. `max_trees` (2,000) and `patience` (50) are under "When the trees stop", and a number such as `n_estimators=200` works as before.

## A range around a predicted number

A model for numbers also learns how far off it usually is: "240, between 205 and 280 (8 in 10)". On average 8 of 10 real values lie inside. Rows that are hard to predict get a wider range.

```python
r = p.train("lightgbm", range=0.9)  # 0.5 to 0.99, "off", or {"share": 0.9, "width": "same"}
r["range"]["inside"]  # the share of validation rows that lay inside
p.predict(r, "new.csv", "out.csv", output="range")  # adds price_low and price_high
```

On the command line: `--answer-range 90` for training and `--output range` for scoring. In the browser: "Range around each answer" under "More", and "Write" on Deploy. The errors come from validation rows, so the model had not seen them; groups stay whole, and with a split by time only the latest two windows count. It takes at least 50 validation rows, and 20 groups when the split is by group. A model that aims for a level (`quantile`) has no range. The range holds on average over many rows, not for each kind of row, and not after a change that comes later: "Record of use" shows whether it still holds. For the target on another scale, both ends are turned back, so they need not lie equally far from the answer.

## Combine models

A stack trains the models you choose and averages their answers. How much each one counts is learned from training rows that the models had not seen.

```python
s = p.train(
    "stack", params={"models": ["logistic", "random_forest", "svm"], "random_forest.n_estimators": 500}
)
s["members"]  # each model: its share in the stack and its score alone
p.tune("stack", {"models": ["logistic+svm", "logistic+random_forest"]})  # which mix is best?
```

`"combine": "average"` counts all models equally and is about six times as fast. Models of different kinds help each other most. On the Model page, "Is the stack better than its models?" shows if the extra work pays; when the gain is within noise, use the best single model. On the command line: `ithax-ml train stack --param models=logistic+random_forest+svm`.

## More than two classes

Nothing extra to set: a target with 3 to 100 labels trains the same models, and each class gets its own probability. The most likely class is the answer, so there is no threshold.

```python
run = p.train("lightgbm", metric="f1_macro")
run["curves"]["classes"]  # precision, recall, F1 and ROC AUC per class
run["curves"]["matrix"]  # real classes in rows, predicted classes in columns
p.predict(run, "new.csv", "out.csv", output="both")  # adds one probability column per class
```

`accuracy` hides rare classes. `balanced_accuracy`, `f1_macro` and `roc_auc_macro` count every class the same. `brier` adds up the squared errors of all classes, so it goes up to 2. The usual split needs enough rows of each class for every fold; it names the classes that are too rare.

## A graphics card

A graphics card takes one trial at a time, while trials on the processor go on beside it. With `params={"xgboost.device": "auto"}` only XGBoost uses it. When the card is missing or full, the processor takes over and the run says so.
 The curved support vector machine is left out above 5,000 rows and the neural network above 100,000 rows, unless you name them.

On the command line: `ithax-ml train auto --minutes 10`, or `ithax-ml train lightgbm --search --trials 40 --range num_leaves=8..64`. In the browser, choose "Find the best model", or a model and then "Search for good ones". "Finish now, keep the best" ends it early without losing anything. The run shows how the search went, the score of each kind, which settings mattered and every trial. When the best value lies at the edge of its range, it says so.

A search is no substitute for better columns or more rows.

## Name runs and write down what you think of them

A name takes the place of the label. The run itself never changes, and the log says only that a note changed, not its words.

```python
p.note(a, "Without the postcode. Ask Ann first.", name="No postcode", tags=["idea"], favourite=True)
p.runs("ann", tag="idea")  # runs with these words in their name, tags or note
```

On the command line: `ithax-ml note 1 "Ask Ann first." --tag idea --star`, `ithax-ml runs --tag idea` and `ithax-ml note 1 --hide`. In the browser, "Note…" on a run has the same, each line of the list has a star, and from eight runs on there is a search field. The note goes into the model card when you register the run.
