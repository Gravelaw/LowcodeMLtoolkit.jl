# Prepare columns for models

Preparation learns from the training rows only, and is repeated for every new row.

## Prepare the columns

Missing numbers are filled, labels are encoded and numbers are scaled without asking. For more, let the training rows decide, or set it yourself. Look first:

```python
p.preview_prep("logistic")  # what automatic preparation would do to each column
a = p.train("logistic", prep="auto")
b = p.train("logistic", prep={"outliers": "iqr", "columns": {"Fare": {"transform": "power"}}})
a["preparation"]  # what was done, and in how many folds each column was kept
```

| Setting | Values | What it does |
| --- | --- | --- |
| `outliers` | `keep`, `iqr`, `far`, `percentile` | pulls extreme numbers in to a limit: 1.5 or 3 times the middle range, or the outer 1%. The limit also holds for new rows |
| `scale` | `standard`, `robust`, `minmax`, `off` | what models other than trees see: distance from the average in standard deviations, from the middle in quartile distances (a few extreme values then do not change the unit, but stay extreme; `outliers` tames them), or 0 for the lowest and 1 for the highest value |
| `transform` | `none`, `auto`, `power` | pulls in a long tail (Yeo-Johnson); `auto` only for skewed columns; trees ignore it |
| `bins` | 0, or 2 to 20 | puts a number in groups of about equal size |
| `categories` | `labels`, `target`, `auto` | one column per label, or the average target per label; `auto` averages above 20 labels |
| `text` | `auto`, `words`, `labels`, `answers`, `pieces` | counts words (TF-IDF); `auto` for columns that hold sentences; `answers` and `pieces` are explained below |
| `interactions` | 0 to 50 | adds up to this many products of two numbers, if they add something |
| `select` | `all`, `auto`, a number | drops constants, near copies and columns that do no better than a shuffled copy; or keeps the best few |
| `copies`, `alike` | `keep`, `drop`; 0.8 to 1 | of columns that say the same, such as a country and its code, `drop` keeps the one with fewer blanks. They say the same when, in 98% of the rows, each label of one goes with one label of the other, in both directions; for numbers it is the correlation. The target is not looked at |
| `groups` | 0, or 2 to 50 | puts similar rows together and tells the model which group a row is in |
| `unusual` | yes or no | tells the model how unusual the whole row is compared with the training rows |
| `pca` | a share or a number | mixes the numbers into fewer components |
| `squeeze` | 0 to 100 | adds this many columns that sum up the whole row: the narrow middle of a network that learns to rebuild each row (autoencoder), so relations in curves count too. Needs PyTorch for training. On made-up curved data it lowered the error of a straight-line model by 13% and hardly helped trees. `squeeze_layers`, `squeeze_noise` and `squeeze_rounds` change the network. Try `pca` first |
| `numeric_missing` | `median`, `mean`, `common`, `zero`, `estimate`, `auto`, `keep` | fills blank numbers. `estimate` works out a likely value from up to 10 other columns. `auto` decides per column, see below. `keep` leaves them, for tree models only |
| `label_missing` | `own`, `common` | a blank label counts as an answer of its own, or as the most common label |
| `missing_flag`, `max_categories`, `max_words` | | marking blanks, and how many labels and words to keep |

`outliers`, `transform`, `scale`, `bins`, `categories`, `text`, `numeric_missing` and `label_missing` can differ per column. A free text column needs the role `feature`. On the command line: `ithax-ml prepare logistic --auto-prep`, then `ithax-ml train logistic --auto-prep --prep Fare:bins=5`. In the browser, open "Preparation" and press "Show what this does".

## Several answers in one cell

A cell such as "asthma; diabetes" counts as one label, and every combination as another. With `text="answers"` for that column, each answer gets a column of its own, whatever the order in the cell. What stands between the answers is found: a semicolon, a vertical bar, a line break or a comma. The model form asks when a column looks like this. "Automatic" splits by itself, but never at a comma, because "Oslo, Norway" is one answer.

## Pieces of letters

In a column of names or product codes, nearly every spelling is a label of its own, and "Jonson" has nothing to do with "Johnson". With `text="pieces"` the model compares pieces of three and four letters instead, so texts written almost alike get almost the same numbers. The pieces are reduced to 30 columns. The model form asks when most spellings occur only once. Results are better for some models and worse for others, so compare with a run without; "Automatic" never chooses it. Reasons and importance speak of the text as a whole. The model file holds the pieces, which can be parts of real names, and the model card says so. If the wrong spellings are few, joining them on the Clean page is better.

```python
p.train("lightgbm", prep={"columns": {"name": {"text": "pieces", "piece_columns": 50}}})
```

`piece_from` and `piece_to` set the letters of a piece, `max_pieces` how many are known (5,000). On the command line: `--prep name:text=pieces`.

## Parts of a date

A model sees a date as one long number and cannot tell morning from evening. With `dates="parts"` it also gets the hour and the weekday, and the month when the rows to learn from cover twelve months or more. With a split by time the date itself is left out, since every later date is one the model has never seen. Times with a zone are turned into UTC when a file is read, so hours are UTC then, not local time.

```python
p.suggest_prep()  # which columns look like this, and the settings that help
p.train("logistic", prep={"dates": "parts", "columns": {"conditions": {"text": "answers"}}})
```

On the command line: `--prep conditions:text=answers --prep dates=parts`.

## Keep the preparation with the table

`p.prep("passengers", "auto")` stores the settings, and every new run that brings none of its own uses them. In the browser: Data page, "4 Prepare for models". `p.prep("passengers", None)` goes back to the standard ones, and `prep={}` uses the standard ones for one run.

## Let whole rows count

`groups` and `unusual` look at all columns together, which a linear or logistic model cannot do by itself. They never see the target, and are learned again in every fold like the rest. The run shows the groups with their size, their average target and how stable they are, and the average target from the most ordinary to the most unusual rows. Tree models find most of this alone, so compare with a run without them.

## Try preparation settings too

Put `prep.` before the name. Every combination with the model settings is scored on the same folds, at most 200 in all:

```python
t = p.tune("logistic", {"C": [0.1, 1], "prep.groups": [0, 4, 8], "prep.outliers": ["keep", "iqr"]})
t["spec"]["prep"]  # the preparation of the best trial
```

On the command line: `ithax-ml train logistic --grid prep.groups=0,4,8`. In the browser, open "Try other preparations too" and tick some. A chart shows which values did well. Settings for single columns cannot be tried this way, and forecasts have no preparation. With many trials the best score is a little too good, because it was picked for being the best; the locked test rows give the honest one.

## The table the model gets

On a run, open "How the columns were prepared" and choose "The table the model gets" under "Show". You see the first 100 learning rows as the model got them, and for each column which input it was made from and what was done. "Save as CSV" and "Save as Parquet" write all learning rows with their row number, fold and target, to the last digit. Test rows are never in it. The preparation was learned from all of these rows together, so own folds made from the file give scores that are too good. You can add the file to the same project as a table. As long as nobody changed it, the app recognises it: test rows that you set aside later stay locked in it, and in what you make from it a person is asked where they cannot be told. A file that was changed, or that is added to another project, is a new table to the app and can show them. So is one that was written before this version. Also `ithax-ml prepared 3 --out table.csv`, or `p.save_prepared(run, "table.csv")` in Python. `p.prepared(run)` gives the rows as a data frame; a file that you write from it yourself is not recognised.

## Learn a target of numbers on another scale

Prices, sales and views often have a long tail: many small values and a few very large ones. The Model page says so, and "Try both" trains with and without the logarithm. Scores, predictions and explanations stay in the units of the target.

| Scale | For | Command |
| --- | --- | --- |
| `log` | Values above 0 with errors that grow with the value | `--target-scale log` |
| `both_sides` | Zeros and values below 0, such as profits and losses | `--target-scale both_sides` |
| `share` | Values between 0 and 1 | `--target-scale share` |

The answers stand for the average or for the middle (`--answer average` or `middle`). On a logarithm a model finds the middle, and sums of its answers come out a quarter or more too low. For the average, Ithax-ML adds a correction that it learns from training rows the model had not seen. That is the usual choice when you choose by RMSE or R²; for other scores it is the middle, which has the smaller typical error. Learning the correction takes up to six times as long. It is uncertain with fewer than 100 rows, or when a few values hold most of the sum, and the run then says so.

```python
p.look_at_target()  # is there a long tail, and which scales fit?
p.train("ridge", target_scale="log")  # average for RMSE
p.train("ridge", target_scale={"scale": "log", "answer": "middle"})
p.train("lightgbm", grid={"target.scale": ["none", "log"]})  # try both
```

Counts and amounts with many zeros do better with the goals `poisson` and `tweedie`, which work with ratios already. A support vector machine aims near the middle by itself, so for RMSE and R² its answers get the same kind of correction. `log_target=True` is the older setting: the logarithm of 1 + the value, answering with the middle. Forecasts still use it. The metrics `rmsle` and `mape` measure relative errors.
