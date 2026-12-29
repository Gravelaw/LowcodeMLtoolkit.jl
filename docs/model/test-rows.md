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

## Count over a time or a size

6 visits in 3 days are more than 10 in 30. If every row covers another time, area or number of people, choose that column under **Is it a count or an amount over a time or a size?**, or:

```
ithax-ml roles visits --counted-over days
```

```python
p.count_over("visits", "days")  # None goes back
```

The model then predicts the count for one day, and a row that covers more days counts more. With the goal `poisson`, this is what statistics calls an offset or exposure. It works with every kind of model.

- **Multiply the answer** with the days of your row.
- Rows without days, or with 0 or less, are left out.
- There is no range around these answers yet, because short periods vary much more than long ones.

## Choose the split that matches real use

| Your rows | Use a column as | Then |
| --- | --- | --- |
| Several rows per patient, customer or machine | Group | all rows of one stay together |
| The model will be used on later rows | Time | test rows are the last ones |
| Neither | | rows are drawn at random, with the same share of each outcome |

The app asks when it sees repeated ids or dates. Without the right split, a model is tested on what it has already seen, and scores look too good.

If you combine tables, do it before you split.

A very large group, such as a school with 15% of all rows when 10% are set aside, is always kept for learning. The test score then says nothing about it.

If test rows are the same as rows to learn from, the split says how many. Remove repeated rows on **Data** and split again. But two people can have the same answers too: where the table can't tell, you get the number and decide.

With a **Group** or an **Identifier**, the split also looks for rows that were added again under new numbers, such as a second patient number. Compare repeated rows without the number columns to remove them.

## Is a column known before the outcome?

Only you can say. A fee charged when a customer leaves gives the answer away. The app points at such columns and asks whether you know them before. It also names columns that give the target only together, such as the last day and today for the days left, even if the target stops at 130.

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

## Keep the test rows for next month's file

Next month's file holds last month's rows. With new test rows, a model would learn from most of the old ones, and the scores of both tables couldn't be compared. So the app proposes **Keep the test rows of** the first table when at least half of them are in the new one.

```
ithax-ml split orders_june --keep orders_may
```

```python
p.split("orders_june", keep="orders_may")
```

- Use the column that names each row as **Identifier**. Then a test row stays one even if its answer or another value changed.
- If the latest rows are the test, and in forecasts, new ones are always drawn.
- If you draw new ones, each run says how many test rows of the other table it learned from.

## How long they stay locked

The same rows stay locked in copies, combined tables and newer files, even after you remove their table. That ends when you set test rows aside again in newer rows of the same table, or delete the old files under [Free up disk space](../data/storage.md#free-up-disk-space).

If a formula, two dates or a query made what you predict, a file with any of the columns behind it counts too.

Rows that "remove repeated rows" left out stay locked too if you undo it and they repeat a test row. They count in no score. To use them, set test rows aside again.

If every row of a newer file differs in the same column, nothing is locked, and a note says that they may be the same rows.

## Use the test rows once

When you are done choosing, score one model on them:

```
ithax-ml evaluate 3
```

The answer has a range: "RMSE on the test rows: 21.4, between 19.8 and 23 (95% range). The average: 35.2. Clearly better." The look is recorded, and a second one gets a warning.

If the score is much worse than in training, the test rows differ from the others, or a column knew the answer.
