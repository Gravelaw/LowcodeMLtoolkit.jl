# Groups and unusual rows

Find rows that are alike, and rows that are like no others. Neither needs a column to predict.

## Find groups of similar rows

```python
g = p.find_groups("passengers", features=["Age", "Fare", "Pclass", "Sex"])
g["result"]["groups"]  # the size of each group and what sets it apart
p.save_result(g, "passenger groups")  # every row with its group, as a new table
```

If you don't say how many groups, 2 to 10 are tried. Which columns you choose matters more than the method.

**You always get groups, even from noise.** So check:

| Number | Says | Good |
| --- | --- | --- |
| Silhouette | how clear the groups are | clearly above the value for shuffled data, shown beside it |
| Stability | whether they return with other rows | near 1; 0 is chance |
| Comes back | the same for one group | 75% or more; don't rely on one below 60% |

Give the groups names, because their numbers change when you search again:

```
ithax-ml name-groups 3 2="big spenders"
```

`method="gaussian_mixture"` allows stretched and overlapping groups, and gives each row a probability.

## Find unusual rows

Say how many rows you can check. The data can't say how many are wrong.

```python
u = p.find_unusual("passengers", handle="20/1000")  # 20 out of every 1,000
u["result"]["top"]  # the rows, and the columns that make them stand out
p.explain_row(u, row=259)
```

| `method` | Good for |
| --- | --- |
| the distance (standard) | impossible combinations, such as a normal weight with an impossible height |
| `isolation_forest` | data of any shape; weaker with many labels |
| `neighbours` | rows that are odd for their surroundings; needs 2,000 rows, better with 20,000 |
| `autoencoder` | relations in curves; needs [PyTorch](../model/networks.md#install-pytorch) and time |
| `ecod` | values far out in single columns, also on the short side of a long tail; needs [PyOD](#more-methods-with-pyod) |
| `hbos` | several rare values in one row, also with long tails; fast; needs PyOD |
| `gmm` | tables with several kinds of usual rows, such as two machines; needs PyOD |
| `mcd` | many rows that are wrong in the same way, up to about one in five; needs PyOD |

Not sure? Start with the distance, then add a second one. On the page, **Which method fits?** says the same.

No method is best for all tables. `ithax-ml unusual-side-by-side 1 2` shows which rows several of them flag. And unusual isn't the same as wrong. A few extreme rows can hide others: remove them and search again.

The result of an autoencoder always shows the distance and the forest beside it. Prefer one of them if it finds as many.

**What stands out in each row** shows the most unusual rows by the columns that count most. One dark field is one odd value. Many pale ones are a row that is a little odd everywhere.

## More methods with PyOD

[PyOD](https://pyod.readthedocs.io) is a library for unusual rows. It is an extra, because it brings 60 to 85 MB of other packages:

```
uv tool install "ithax-ml[pyod]"
```

Then its four methods work like the others:

```python
u = p.find_unusual("machines", method="gmm")  # tries 1 to 6 kinds of usual rows
u["result"]["kinds"]["found"]  # how large each kind is and what sets it apart
```

Only the search needs PyOD. Answers for new rows, exports and services work without it, because the model keeps a few numbers and no row of your table.

- **ECOD** counts how many rows lie as far out. Beyond the last ten rows of a column it makes no difference, so that the model names nobody's value.
- **HBOS** misses a single extreme value, and gives many rows the same score. Then more rows are flagged than you asked for, and a note says so.
- **Gaussian mixture** takes a crowd of similar wrong rows for a kind of its own. Look at the kinds it found.
  Its reasons compare a value with the one that goes best with the rest of the row, not with the middle of the table.
- **MCD** is made for numbers. If a note says that another seed can give another answer, trust it only where a second method agrees.

The other methods of PyOD are left out. Some are here already (isolation forest, LOF, autoencoder). Some have to keep rows of your table in the model, such as k nearest neighbours. The rest found nothing in our trials that these don't find.

## If you know some cases

```
ithax-ml unusual payments --handle 20/1000 --known fraud=1
```

The column `fraud` is left out of the search and only used to count: "14 of your 20 known cases are among the 570 flagged rows". From about 50 known cases on, a [model with a target](../model/train.md) usually finds more.

## Let somebody check them

Turn flagged rows into a table that a model can learn from:

```
ithax-ml make-list 3 --kind xlsx
ithax-ml read-list 1 checked.xlsx
```

1. The list holds the flagged rows and some random ones, mixed, without saying which is which. The random rows show what the search missed.
2. Somebody writes yes or no in the column `verdict`. Blank means nobody knows.
3. Reading it back makes a table with the verdict as target, and says how many flagged and random rows were real.

One random row stands for many others, and scores count it that way (`stands_for`). To let the model learn with these weights too, add `--with-weight`, and compare both.
