# Choose what to predict, and set test rows aside

A model is only worth what it can do on rows it has never seen. So the test rows are locked away first.

## Before a model can learn

Before a model can learn, press "Choose what to predict…" on the Data page, in step 3. Three short steps follow: the column to predict, the columns to learn from, and the test rows. The second step names columns that may give the answer away or hold nothing, and asks which whole numbers are codes, such as 1 = north, 2 = east. You can come back and change each step.

The strip on top shows the rows to learn from and the locked test rows. Its "Next" link names the next step.

Add `--json` to any command to get the full result for a script.

## Choose the split that matches real use

Give a column the role `group` (patient, well, customer) and its rows stay together. Give a column the role `time` and validation rows always come after the training rows. The split then follows the role unless you name another strategy.

When rows stay together by a group and the target is an outcome, each part also gets its share of every outcome, as near as whole groups allow. An outcome that only one or two groups have is kept for learning. After the split, the Data page says how often the rarest outcome is in the test rows and in each fold. A part without an outcome is named, with the advice to use fewer folds, and rows to learn from that hold only one outcome are refused.

## Rows that belong together

If one customer is in the rows to learn from and in the test rows, a model is tested on what it has already seen, and scores look too good. "Choose what to predict" asks, one question at a time:

- "Keep the rows of each customer_id together?" It is asked when at least 5% of the rows share their value with another row and the column has at least 20 different values. The name must say what a row is about, or two other columns must hardly change within one value.
- "Will the model be used on later rows?" It is asked when there is a date, or a number that rises with the rows.

Yes gives the column the use Group or Time. No is remembered, also for next month's file. Nothing is regrouped without an answer, and an unanswered question fails one check before a model goes live. Copies of rows are counted, with a link to the fix.

```python
p.related_rows("visits")["questions"]
p.roles("visits", customer_id="group")  # yes
p.independent("visits", ["customer_id"])  # no
```

On the command line, `ithax-ml split` prints the question with both answers: `ithax-ml roles visits customer_id=group` or `ithax-ml roles visits --independent customer_id`.

If an id is there only a few times too often, the split warns: remove these copies, or use Group. Columns that only count the rows, such as `rowid`, are no input unless you choose them.

## Name the outcomes

When the same outcome is written in several ways, such as "Oslo" and "OSLO", a model learns each as an outcome of its own. "Choose what to predict" asks about spellings that look alike, and under "Names of the outcomes" every outcome can get another name. Two with the same name are joined. An empty name means unknown: those rows are not used. The table stays as it is, a new split is needed, and outcomes of later rows may still use the old names.

```python
p.outcomes("cities")  # every outcome with its rows, and which look alike
p.outcomes("cities", {"OSLO": "Oslo", "not sure": None})
```

On the command line: `ithax-ml outcomes cities --name OSLO=Oslo --unknown "not sure"`.

## Check for leakage

`ithax-ml profile passengers --scoring-table new` warns about columns that nearly equal the target, single values that always go with one outcome (every row that says "Withdrawn" is a non-responder), numbers that alone tell a yes from a no, ids that go with the target, and labels that only exist in the new rows. Nothing is removed for you.

## Is it known before the outcome?

Only you can say. The workbench asks where you choose the inputs and again on a run, with "Yes, I know it before" and "No, leave it out", and does not suggest opening the test rows until you have answered. On the command line a run prints the question. Answer with `ithax-ml roles trial --known-before CLOSED_REASON` or `ithax-ml roles trial CLOSED_REASON=ignore`. The answer is remembered and written in the log. "Change" beside it, or `--not-known-before CLOSED_REASON`, takes it back, and so does leaving the column out. After training, the run names up to three inputs that its predictions rely on most and that you have not answered for, and asks about each once.

## Left out unless you say so

Columns that name the rows, such as `customer_id`, and columns that were summarised from the same rows as the target are no inputs by default. Tick them, or give them the role `feature`, to use them.

## Combine before you split

Make the training table with "Combine tables" or `p.save_query`, then set roles and split that table. Do not calculate averages or ranks of the target over several rows in SQL: the test rows would be part of them. New rows to score need the same: `p.combine(..., like="the training table")` does it for new tables, or give the model the original tables.

## Use the test rows once

`p.final_evaluation(a)` records the look before it opens the rows. A second look at rows from the same file gets a warning, also after a new split.

## Read the test score with its range

The result says for example "RMSE on the test rows: 21.4, between 19.8 and 23 (95% range). The average: 35.2. Clearly better." The range shows how much chance is in the score. With few test rows it is wide. The same is done for the lead over the simple guess, and `range["verdict"]` is `passed` when the whole range is better, `failed` when it is worse, and `unclear` in between. Only `passed` meets the check before a promotion. There is no range for fewer than 30 test rows or 20 groups, for the median or largest error, or for a forecast, which is tested on one stretch of time. When the score is further from validation than chance explains, the result says so: the test rows differ from the others, or an input knows the answer.
