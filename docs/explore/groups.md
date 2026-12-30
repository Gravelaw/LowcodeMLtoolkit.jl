# Groups and unusual rows

Find rows that are alike, and rows that are like no others. Neither needs a column to predict.

## Find groups of similar rows

On **Explore**, choose **Which rows are alike?** and the columns to compare. In code:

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

On **Explore**, choose **Which rows are unusual?**. Say how many rows you can check, because the data can't say how many are wrong.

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

- Not sure? Start with the distance, then add a second one. `ithax-ml unusual-side-by-side 1 2` shows which rows both flag.
- A few extreme rows can hide others: remove them and search again.
- Unusual isn't the same as wrong.

**What stands out in each row** shows the most unusual rows. One dark field is one odd value. Many pale ones are a row that is a little odd everywhere.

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

Only the search needs PyOD. Answers for new rows, exports and services work without it.

- **HBOS** misses a single extreme value, and can flag more rows than you asked for.
- **Gaussian mixture** takes a crowd of similar wrong rows for a kind of its own. Look at the kinds it found.
- **MCD** is made for numbers. If a note says that another seed can give another answer, trust it only where a second method agrees.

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
