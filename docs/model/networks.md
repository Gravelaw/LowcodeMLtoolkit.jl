# Draw a neural network

On tables, boosted trees are often as good as a neural network or better, and quicker. Train one first, so you know what a network has to beat.

## Install PyTorch

Only training needs it: `uv tool install --torch-backend auto "ithax-ml[networks]"`. Name your other extras again, such as `[gpu,mcp,networks]`. `--torch-backend auto` chooses the build that fits your graphics card; without it, Windows gets the build for the processor only. `ithax-ml gpu` then says if networks can use your card. A network learns on the processor unless you change "Runs on".

## Draw it

On the Model page, choose "Build a neural network".

1. Begin with one of the ready-made networks. Each can be trained as it is.
2. Click a block at the left to add it after the chosen one, or drag it onto the canvas. On an arrow, it goes in between. To draw an arrow, drag from the dot below a block.
3. The number beside each arrow is the size of what goes along it. When something cannot work, the page says why and mostly has a button that repairs it.
4. "Save" makes a new version. "Train it" saves too, and opens the Model page with the network chosen.

Everything works without a mouse too: the list "Keys" at the right names the keys.

## Set every block

Click a block, and its settings are in the panel at the right: the main ones first, the others under "More settings". There you can leave out the constant (bias), choose how the weights begin, give the block a stronger or weaker penalty for large weights than the rest, let it learn faster or slower, or let it keep the weights it begins with. Normalize works over the rows of a step, within each row, or by the size of each row (RMS), and has its momentum and epsilon there, Attention its dropout, Leaky ReLU its slope. The usual values are good ones. A changed setting names the usual value and has a button that brings it back. On the drawing, "2 changed" counts those under "More settings". A block of your own shows the settings of the blocks inside it. For one run only, change them on the Model page under "Settings of its blocks", also as a list of values to compare. `ithax-ml network list` names all settings.

## Let numbers go in as ranges

"One line per column" can take a number with one weight, as waves, or in ranges. For ranges, each column is cut so that about as many training rows fall into each, 16 unless you change it. A network then follows jumps and bends more easily. The cuts come only from the rows it learns from, and are not learned. The run lists them in the units of the column. Values beyond them are followed in a straight line, and predictions come with a note that says how many there were. On six real tables, ranges helped a lot on two (planets and video views, 22% and 12% less error) and not on the other four. So it is worth a try when a boosted tree beats the network.

## Choose the loss

The loss is what the network makes small while it learns. It is a setting of the block "Answer", and the drawing names it. Only what suits the target of your project is offered:

| The target | Loss | It aims for |
| --- | --- | --- |
| classes | `cross_entropy`, the usual one | true chances |
| | `focal` | rows that it still gets wrong, which helps when one outcome is rare. Its chances are no real shares then, and the run says so |
| numbers | `squared`, the usual one | the average |
| | `huber` | the average, with extreme values counting less |
| | `absolute`, `quantile` | the middle, or a level such as 90% |
| | `percentage` | small errors in percent |
| | `poisson`, `tweedie` | counts, or amounts with many zeros. The answer is always above 0 |

The score that compares runs is another choice. You make it with "Choose by" on the Model page, and it can be any score, whatever the loss is. For numbers, "What to aim for" on that page can also put another loss above the one in the drawing, for this run alone. In Python that is `params={"output.loss": "focal"}` for a setting of the drawing, or `"objective": "absolute"` for the run.

## Learn the rows first

With few rows, a network can first learn to give the rows back, with some of their values hidden, and only then look at the target. Its layers then begin with what the columns have in common. Set "Rounds of learning the rows first" on the Model page to 50, or `params={"rebuild_first": 50}`; it is off unless you do. `noise` and `noise_kind` say how much is hidden and how. In four trials with 150 and 600 made-up rows the error fell by 2% to 15%. It takes up to four times as long.

## Let several networks answer together

"Members" in the block "Answer" trains several small networks in one drawing, and the answer is their average, which is usually steadier than a single one. The members share almost all weights: each has only its own factors behind the first block and its own last step, so 8 members are hardly larger than one network. They do take longer, up to 8 times for 8. On six real tables, 8 members had a lower error than one network on every one: between 8% and 14% lower on four (cancer, planets, video views, card fraud), and hardly lower on two (diabetes, chess). A boosted tree was still better on planets and video views, and far quicker. 8 is a good start on a processor and 32 on a graphics card. In Python that is `params={"output.members": 8}`. The PyTorch code has a function `together` that takes the average.

## Read the last readings of a log in order

An average hides whether something climbed, or what came before what. A network can read the readings one after the other:

1. On "Combine tables", choose "A summary of the time before" and tick "the last ones" for the columns of the log. Up to 100 readings then stand side by side, such as `speed_back_1` for the latest, with how long ago each one was. None is from after the time of the row. See "The last rows side by side".
2. Begin with the ready-made network "Readings over time". Its block "Readings" finds these columns by their names and puts them in order. You can also choose them, and how many to read.
3. "Memory" goes through them from the oldest to the latest and keeps what matters, as a GRU or an LSTM. "Sliding window" looks at a few neighbours at a time and is quicker. "Attention" compares every reading with every other one, and knows their order when you set "Order of the lines" to waves or learned.

A row with few readings, or none, is no problem: what is not there is skipped. All other steps stay as they are, because the readings are ordinary columns, and a boosted tree can use them too.

Train that tree first, and give it averages as well. On made-up machines with 20 readings of two sensors, a tree was nearly as good as a network when the level or a trend decided (ROC AUC 0.82 and 0.79 against 0.84 and 0.81). When it mattered which sensor jumped first, Memory reached 0.96 and the tree 0.89, and averages alone told nothing. More readings take longer: 100 of two sensors for 1,500 rows took about a minute, and the tree 10 seconds. With many readings, what the model relies on is measured on fewer rows, and the run says on how many.

## Put a network in the place of another model

Choose the network under "Model" and leave the rest: the inputs, the preparation, the logarithm of the target, the split, the score, the threshold and what the model aims for stay. So do all steps after the training, from comparing and explaining to versions, scoring and live use. Two things differ. A tree can read blanks and a network cannot, so with "Leave missing" it gets the middle value and a column that marks the blanks. And a network of your own cannot be part of a stack or an average, or predict survival.

## Make a block of your own

Choose several blocks with Shift, then "Make one block…". It takes their place, can be repeated up to 20 times, and stands in the list of blocks in every project on this computer. A network holds a copy, so a later change to the block changes no network until you say so there.

## Prepare the table

Networks mind extreme values, very different scales and rare labels, and trees do not. The page looks at your table and says what to change, with a button that does it. The steps are learned from the training rows, as always.

## Train it

The left-out rows of each fold decide when to stop, and the rounds with the best score on them count. The run shows the curves of both, the drawing, and the size of each layer. When the training curve falls and the other one rises, the network learns rows by heart: use fewer units, more Dropout or a larger penalty. Another computer or a graphics card can give slightly different numbers.

## Follow its advice

Under "How the network learned", one sentence says how the training went: the steps were too large, the error was still falling at the last round, it learned its rows by heart, or it looks normal. Where one setting should help, a button copies the run with that setting changed. The form shows the old and the new value, and "Put the old value back" undoes it. "Add to report" under the curves keeps the sentence and the suggestion too. Nothing is trained until you press "Train". "Step size and gradient" shows how large the steps were in each round and how strongly the errors pulled.

## See whether it is better

Under "Compare with", a boosted tree with its usual settings is chosen, and the run that you change next, or the version of the drawing before this one. They learn from the same rows, folds and inputs, with the same preparation. What was trained in the same way before is not trained again. The run then says for each of them "Clearly better", "Clearly worse" or "No clear difference", with the difference, its 95% range, what was changed and the time. A run that won a search is never called clearly better, because it was chosen for its scores on these same rows. "Add to report" keeps the comparison. In Python and on the command line, name them yourself:

```python
run = p.train("custom_network", params={"network": "churn"}, beside=["tree", "churn@1", "0003"])
p.beside(run)  # how it does against each of them
```

`ithax-ml train custom_network --param network=churn --beside tree --beside 3` does the same. `tree` and the number of a run work beside every kind of model.

## Change how it learns

These are under "Settings of the training". The usual size of a step follows the way of learning: 0.001 for AdamW and 0.05 for SGD. SGD also has its momentum. A gradient longer than 1 is shortened, and you can change that limit or take it off with 0. When a few values of the target are extreme, choose the loss "Huber" in the Answer block, or "The average, extreme values count less" under "What to aim for" (`objective=huber`). An error then counts squared up to a distance of 1 usual spread (`extreme_from`), and only in proportion beyond it.

"Search for good ones" also tries the settings of the blocks, and a grid can compare several networks.

A run keeps the drawing it learned with, also when you change or delete the network later. Versions, scoring, drift and the export work as for other models, and none of them needs PyTorch.

```python
p.networks()  # yours, the ready-made ones, and the blocks
p.save_network("churn", p.network("careful"))
p.check_network("churn")  # sizes, problems and what to change
run = p.train("custom_network", params={"network": "churn", "dense_1.units": 32, "dense_1.bias": "no"})
p.tune("custom_network", trials=20, params={"network": "churn"})
p.train("custom_network", grid={"network": ["churn@1", "churn@2"]})  # which drawing is better?
print(p.network_code("churn"))  # the same network as PyTorch code
```

A network is plain JSON with `nodes` and `edges`, in the folder `networks` of the project. On the command line, `ithax-ml network start careful churn` begins, `show` and `save` let you change it in an editor, and `check` looks at it. Then: `ithax-ml train custom_network --param network=churn`. An AI assistant can draw, check and train networks as well.

Networks read tables and predict a number, a class or [the next periods](forecasting.md). They can also read the last readings of a log, see above. Images and texts are not possible yet. A network cannot be part of a stack.
