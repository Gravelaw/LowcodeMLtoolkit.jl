# Prepare columns for models

Blanks are filled, labels encoded and numbers scaled without asking. Everything is learned from the training rows only, and repeated for every new row.

To do more, let the app decide, or set it yourself:

```python
p.preview_prep("logistic")  # what automatic preparation would do
a = p.train("logistic", prep="auto")
b = p.train("logistic", prep={"outliers": "iqr", "columns": {"Fare": {"transform": "power"}}})
```

```
ithax-ml train logistic --auto-prep --prep Fare:bins=5
```

In the browser: **Data**, step 4, **Prepare for models**, or **Preparation** on the page Model. Always compare with a run without it.

## Settings

| Setting | Values | What it does |
| --- | --- | --- |
| `numeric_missing` | `median`, `mean`, `common`, `zero`, `estimate`, `auto`, `keep` | fills blank numbers; `estimate` uses other columns |
| `label_missing` | `own`, `common` | a blank label is an answer of its own, or the most common one |
| `new_labels` | `average`, `refuse` | what a model does with a label that training never had: answer it like an average row, or refuse the row. For categories that you expect, see [their own rules](../data/columns.md#categories-that-no-row-has) |
| `outliers` | `keep`, `iqr`, `far`, `percentile` | pulls extreme numbers in to a limit |
| `scale` | `standard`, `robust`, `minmax`, `off` | puts numbers on one scale; trees ignore it |
| `transform` | `none`, `auto`, `power` | pulls in a long tail; trees ignore it |
| `bins` | 0, or 2 to 20 | groups a number |
| `categories` | `labels`, `target`, `auto` | one column per label, or the average target per label |
| `text` | `auto`, `words`, `labels`, `answers`, `pieces` | see below |
| `rare_from` | 1 to 100,000 | reads labels with fewer rows than this as one |
| `dates` | `parts` | adds hour, weekday and month |
| `interactions` | 0 to 50 | adds products of two numbers, if they help |
| `select` | `all`, `auto`, a number | drops columns that add nothing |
| `copies` | `keep`, `drop` | keeps one of several columns that say the same |
| `groups` | 0, or 2 to 50 | tells the model which group of similar rows a row is in |
| `unusual` | yes or no | tells it how unusual the row is |
| `pca` | a share or a number | mixes numbers into fewer columns |
| `squeeze` | 0 to 100 | the same with a small network; needs PyTorch |

The first nine can differ per column.

## Text

A column of free text must be used as [Input](test-rows.md#say-what-each-column-is-for) (`feature`).

- `words` counts words, for sentences.
- `answers` splits a cell such as "asthma; diabetes" into one column per answer.
- `pieces` compares pieces of letters, so "Jonson" is close to "Johnson". Good for names and product codes. The model file then holds pieces of real names.

## Compare a number within its group

A haemoglobin of 12 can be high in one hospital and low in another. Under **Compare a number within its group**, choose the number and the group. The model gets one more column: the number minus the average of its group. The number itself stays.

```python
p.train("logistic", prep={"columns": {"hb": {"against": "hospital"}}})
```

```
ithax-ml train logistic --prep hb:against=hospital
```

- The averages are learned from the training rows only, and kept in the run. **Show what this does** shows them.
- Small groups are drawn to the average of all, as if 10 more rows of each had that one. `against_rows` changes the 10.
- A hospital that the model never saw gets the average of all. If all rows of a hospital stay on one side of the split, every hospital in the test is new, and the column only repeats the number. The run says so.

## Keep the settings, or try several

`p.prep("passengers", "auto")` stores the preparation with the table, for all new runs.

To find out what works, put `prep.` before a setting and [tune](tune.md) it:

```
ithax-ml train logistic --grid prep.groups=0,4,8
```

## Predict on another scale

Prices, sales and views have many small values and a few very large ones. The app says so, and **Try both** trains with and without the logarithm.

| `--target-scale` | For |
| --- | --- |
| `log` | values above 0 |
| `both_sides` | values on both sides of 0, such as profits and losses |
| `share` | values between 0 and 1 |

Predictions stay in the units of the target. A model on a logarithm finds the middle, not the average, so its sums come out too low. If you need sums, use `--answer average`, which is standard when you choose by RMSE or R².

For counts with many zeros, use the goals `poisson` or `tweedie` instead: see [Scores](scores.md).

## See the table the model gets

On a run, open **How the columns were prepared**, **The table the model gets**. Or:

```
ithax-ml prepared 3 --out table.csv
```

Don't cross-validate on this file: its preparation has already seen all of its rows.
