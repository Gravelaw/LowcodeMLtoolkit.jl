# Draw a neural network

On tables, boosted trees are often as good as a neural network, and quicker. [Train one](train.md) first, so you know what a network has to beat.

## Install PyTorch

Only training needs it:

```
uv tool install --torch-backend auto "ithax-ml[networks]"
```

Close the app first, and name your other extras again, such as `[mcp,networks]`. The page **Build a neural network** shows the command for your computer. `ithax-ml gpu` says whether networks can use your graphics card. To use it, change **Runs on**.

## Draw it

On **Model**, press **Build a neural network**.

1. Begin with a ready-made network. Each can be trained as it is.
2. Click a block at the left to add it, or drag it onto the canvas. On an arrow, it goes in between.
3. Click a block to change its settings at the right. The usual values are good ones.
4. If something can't work, the page says why, and mostly has a button that repairs it.
5. Press **Train it**.

It works without a mouse too; the list **Keys** names the keys. To keep several blocks as one, choose them with Shift and press **Make one block…**. You can then use it in all projects.

## Prepare the table

Networks mind extreme values, very different scales and rare labels. The page looks at your table and offers what to change.

## Choose the loss

The loss is what the network makes small while it learns. It is a setting of the block **Answer**.

| The target | Loss | It aims for |
| --- | --- | --- |
| classes | `cross_entropy` (usual) | true chances |
| | `focal` | rows it still gets wrong; its chances are no real shares |
| numbers | `squared` (usual) | the average |
| | `huber` | the average, with extreme values counting less |
| | `absolute`, `quantile` | the middle, or a level such as 90% |
| | `percentage` | small errors in percent |
| | `poisson`, `tweedie` | counts, or amounts with many zeros |

The [score](scores.md) that compares runs is a separate choice.

## Read the training

Under **How the network learned**, one sentence says how it went, and a button copies the run with the setting that should help. If the training curve falls while the other one rises, the network learns rows by heart: use fewer units, more dropout or a larger penalty.

Under **Compare with**, a boosted tree learns from the same rows. The run then says **Clearly better**, **Clearly worse** or **No clear difference**.

## Things worth trying

| Try | When | How |
| --- | --- | --- |
| Several networks that answer together | nearly always; takes longer | **Members** in the block Answer, 8 to start with |
| Numbers as ranges | a tree beats the network | **One line per column**, in ranges |
| Learning the rows first | few rows | **Rounds of learning the rows first**, 50 |
| Search for good settings | at the end | **Search for good ones** |

## Read a log in order

An average hides whether something climbed. To let a network read readings one after the other:

1. In [Match by time](../data/match-by-time.md#summaries-and-the-last-few-rows), add **the last ones** of each column.
2. Begin with the ready-made network **Readings over time**.
3. Choose how it reads them: **Memory** keeps what matters, **Sliding window** is quicker, **Attention** compares every reading with every other.

A tree can use the same columns, and is often nearly as good unless the order matters.

## In code

```python
p.save_network("churn", p.network("careful"))  # start from a ready-made one
p.check_network("churn")
run = p.train("custom_network", params={"network": "churn", "dense_1.units": 32}, beside=["tree"])
p.beside(run)
p.train("custom_network", grid={"network": ["churn@1", "churn@2"]})  # which drawing is better?
print(p.network_code("churn"))  # as PyTorch code
```

```
ithax-ml network start careful churn
ithax-ml train custom_network --param network=churn --beside tree
```

## Limits

- Networks read tables, logs and [series](forecasting.md), not images or texts.
- A network of your own can't be part of a stack or predict survival.
- Results differ slightly on another computer or a graphics card.
- Predicting with a trained network doesn't need PyTorch.
