# Choose what to predict, and set test rows aside

A model is only worth what it can do on rows it has never seen. So some rows are locked away first.

On **Data**, press **Choose what to predict**. Three steps follow: the column to predict, the columns to learn from, and the test rows.

```
ithax-ml roles passengers Survived=target PassengerId=id
ithax-ml split passengers
```

## Say what each column is for

On **Data**, choose it under **Used as**, then press **Save**. On the command line, it is the role: `ithax-ml roles visits patient=group`.

| Used as | Role | For |
| --- | --- | --- |
| Input | `feature` | columns to learn from |
| Target | `target` | what to predict |
| Identifier | `id` | names the row |
| Not used | `ignore` | left out |
| Group | `group` | names a person, shop or machine with several rows |
| Time | `time` | when the row happened |
| Weight | `weight` | how many cases the row stands for |

## Choose the split that matches real use

| Your rows | Use a column as | Then |
| --- | --- | --- |
| Several rows per patient, customer or machine | Group | all rows of one stay together |
| The model will be used on later rows | Time | test rows are the last ones |
| Neither | | rows are drawn at random, with the same share of each outcome |

The app asks when it sees repeated ids or dates. Without the right split, a model is tested on what it has already seen, and scores look too good.

If you combine tables, do it before you split.

A very large group, such as a school with 15% of all rows when 10% are set aside, is always kept for learning. The test score then says nothing about it.

If the same row is there twice, one copy can land in the test rows. The split says how many: remove them on **Data** and split again.

## Is a column known before the outcome?

Only you can say. A fee charged when a customer leaves gives the answer away. The app points at such columns and asks whether you know them before.

```
ithax-ml roles trial CLOSED_REASON=ignore
ithax-ml roles trial --known-before VISIT_COUNT
```

Columns that name or count the rows, such as `customer_id`, are left out unless you tick them. `ithax-ml profile passengers` lists columns that look like a leak.

Don't calculate averages of the target over several rows in SQL. The test rows would be part of them.

## Name the outcomes

If "Oslo" and "OSLO" are the same outcome, join them before the split:

```
ithax-ml outcomes cities --name OSLO=Oslo --unknown "not sure"
```

## How long they stay locked

The same rows stay locked in copies, combined tables and newer files, even after you remove their table. That ends when you set test rows aside again in newer rows of the same table, or delete the old files under [Free up disk space](../data/storage.md#free-up-disk-space).

## Use the test rows once

When you are done choosing, score one model on them:

```
ithax-ml evaluate 3
```

The answer has a range: "RMSE on the test rows: 21.4, between 19.8 and 23 (95% range). The average: 35.2. Clearly better." The look is recorded, and a second one gets a warning.

If the score is much worse than in training, the test rows differ from the others, or a column knew the answer.
