# Groups and unusual rows

Find rows that are alike, and rows that are like no others. Neither needs a column to predict.

## Find groups of similar rows

Leave the number out and 2 to 10 are tried.

```python
g = p.find_groups("passengers", features=["Age", "Fare", "Pclass", "Sex"])
g["result"]["groups"]  # size of each group and what sets it apart
p.save_result(g, "passenger groups")  # every row with its group, as a new table
```

- **Groups always come out, also from noise.** Read two numbers first. *Silhouette* says how clear the groups are; compare it with the one for shuffled data and the one for a single stretched cloud without groups. *Stability* says if the same groups return when other rows are used: 1 is identical, 0 is chance. A note warns when either is poor.
- **Look at each group too.** *Comes back* says how much of one group is found again when other rows are used. Below 75% the group is doubtful; below 60% do not rely on it, and a registered version with such a group fails a check before production. A high share is no proof that a group is real.
- **Long tails are pulled in and far values limited first.** Otherwise a few very large amounts decide the groups. This can hide a small group that lies far away; a note then names it. `prep={"transform": "none", "outliers": "keep"}` compares the numbers as they are.
- `method="gaussian_mixture"` allows stretched and overlapping groups and gives each row a probability. It picks the number of groups by BIC.
- Group 1 is the largest. Numbers do not keep their meaning when you search again, so **give the groups names**: `p.name_groups(g, {2: "big spenders"}, {2: "Call them in March."})`. Answers then have a column `group_name` beside the number, in files, over HTTP, in streams and in exports. A registered version keeps the names it was registered with. When you search the same table again, a group that shares at least 75% of its rows with a named one is offered that name; `p.name_groups(g, offered=True)` takes them. On the command line: `ithax-ml name-groups 3 2="big spenders"`. In the browser, choose a group in the table.
- Columns with the role target, id, group, time or ignore are left out, and so are columns whose name ends in "id". Name `features` to choose yourself: the groups depend on it more than on the method.

## Find unusual rows

You say how many rows you can check, because the data cannot say how many are wrong.

```python
u = p.find_unusual("passengers", handle="20/1000")  # 20 out of every 1,000
u["result"]["top"]  # the most unusual rows and the columns that make them stand out
p.explain_row(
    u, row=259
)  # one row in full, or id=... when a column has the role id; also with table="new", or "odd@1" for a registered version
```

- The standard method measures the distance from the average row and knows which columns move together, so it also finds a normal weight with an impossible height. Many extreme rows can hide each other: remove the obvious ones and look again.
- `method="isolation_forest"` makes no assumption about the shape of the data, but misses more when there are many yes/no and label columns. Rows that lie between two groups are missed by the distance, and found by the forest about one time in three.
- `method="neighbours"` (LOF) asks whether a row is odd for its surroundings, so it also finds rows between groups when the table has 20,000 rows or more. It needs 2,000. The model keeps averages of at least 10 rows and no single row. In the published card fraud table it found 398 of 492 cases in the top 1%, the distance 302.
- `method="autoencoder"` lets a small network learn what usual rows have in common, also in curves, and marks the rows that it cannot rebuild. It needs PyTorch and takes longer, see below.
- No method is best for all tables. `p.compare_unusual(1, 2)` puts two or three results side by side: the rows that all flag, and the place of each row in every one. On the command line: `ithax-ml unusual-side-by-side 1 2`; in the browser, tick them under "Results for this table".
- Unusual is not the same as wrong.
- The number becomes a fixed limit on the score, so a row gets the same answer alone or in a file. A later file can therefore have more or fewer flagged rows than planned, and scoring says so.
- `share=0.02` says the same as a share.

## Let a network rebuild each row

An autoencoder squeezes a row through a few numbers and gives it back. What most rows follow gets through; a row that does not follow it comes back wrong.

```python
u = p.find_unusual(
    "parts", method="autoencoder", params={"middle": 8, "layers": "64, 32"}, known="broken=yes"
)
u["result"]["beside"]  # what the distance and the isolation forest flag among the same rows
u["result"]["rebuilt"]  # how well each column comes back
```

- `middle` is how many numbers a row has to pass through, at most half of its columns. `layers` are the sizes before it. `noise` hides a share of the values while it learns, 20% unless you change it, taken from another row (`noise_kind="swap"`) or left at the average (`"blank"`). `network` takes a network that you drew instead of the two sizes.
- The result always shows the distance and the isolation forest beside it, and a note tells you to prefer one of them when it finds as many of your known cases. That happens: in the published card fraud table the network found 247 of 492 cases in the top 1%, the forest 285 and the distance 302. On made-up parts whose measures hang together in curves, it found more than both.
- Each column counts by how well it usually comes back, so a small slip in a column that hangs closely on others weighs more than a large one in a column that hangs on none.
- With the last rows of a log side by side (see "The last rows side by side"), it reads them in order with a memory, and so finds histories that run another way, such as a machine before it fails. For other numbered columns, say so with `over_time="yes"`.
- On the command line: `ithax-ml unusual parts --method autoencoder --param middle=4 --param noise=0.1`.

## Check the result with known cases

`p.find_unusual("payments", handle="20/1000", known="fraud=1")` leaves the column `fraud` out, ranks the rows, and only then counts how many known cases were flagged: "14 of your 20 known cases are among the 570 flagged rows (70%, between 48% and 85%)".

- Known cases never change a score, a flag or a reason. Columns made from the known column are left out too, and test rows that were set aside are not used.
- Add `rest_checked=True` only if somebody checked all other rows. Then you also see how many flagged rows are right, and the PR AUC.
- Below 10 known cases you get counts only. From 50 on, a model with a target usually finds more.
- A note names inputs that almost give the known cases away, such as a column that is filled in only afterwards.
- On the command line: `ithax-ml unusual payments --handle 20/1000 --known fraud=1`.
- A saved group or score that was worked out from the column you want to predict is never used as an input: it would give the answer away.

## From flagged rows to a model with a target

Let somebody check the flagged rows, and learn from the verdicts.

```python
made = p.make_list(
    u, kind="xlsx"
)  # an Excel file with all flagged rows, at most 500, and one random row for every five of them
# Write yes or no in the column "verdict", in Excel for example, and save the file.
back = p.read_list(made["list"], "checked.xlsx")
# "38 of 200 flagged rows were real, and 0 of 40 random ones. Up to 9% of the other rows may still be real."
back["words"]
back["table"]  # a new table with the verdict as target
```

- **The random rows show what the search missed.** They come from all rows that are not on the list for their score. The order is mixed and the file does not say which rows were flagged, so nobody is swayed. A known answer in the table, such as the target, is left out of the file.
- Leave the verdict blank when nobody knows. Such rows are left out and never count as no; the checked rows then stand for them.
- **An Excel file or a CSV file.** In the Excel file each cell of the verdict offers yes and no, ids stay as they are, and sorting by a heading keeps the rows together. Its last sheet says how to fill it in. Without `kind` you get a CSV file, for any program.
- With a column of the role id, verdicts find their rows by it. An id that repeats is refused, and so is one that is not on the list: Excel drops zeros in front of a number and digits after the 15th when it opens a CSV file. The other columns are compared too, so a list is refused when one column was sorted or moved without the others. Without such a column the list has row numbers and a checksum of the table.
- The new table has a weight, `stands_for`: 1 for a flagged row, and for a random one the number of rows it stands for. **Scores count by it, learning does not**, because one random row can stand for a thousand others. `p.train("lightgbm", learn_weight=True)`, or `--with-weight`, learns with it too. Both are scored the same way, so compare them.
- `p.lists()` shows the lists with what was found on each, also who checked them if you say so with `judge="..."`.
- On the command line: `ithax-ml make-list 3 --kind xlsx`, `ithax-ml read-list 1 checked.xlsx`, `ithax-ml lists`. In the browser: "Make a list to check…" beside the flagged rows.
