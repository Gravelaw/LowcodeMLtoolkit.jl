# Summarize one table

Turn many rows into few: a log into one row per machine and hour, orders into one row per age group, measurements into one row per 15 minutes. The original table stays as it is.

1. On **Data**, press **Combine tables** and choose **Summarize one table**.
2. Choose the table.
3. Under **What does one row stand for?**, choose a column. Add more columns to get one row for each combination.
4. Check how each column is grouped. The page suggests a way for each.
5. Choose the summaries of the other columns: averages, totals, the last value, [your own](combine.md#your-own-summary) and so on.
6. Look at how many rows come out, the smallest groups and the first rows.
7. Give the table a name and press **Save as a new table**.

![Orders with one row for each product and month: how many rows come out, the smallest groups, and a note about time.](../images/summarize-light.png)

When the table changes, press **Update this table**.

## Ways to group

| The column holds | You can take |
| --- | --- |
| labels, codes, yes or no | each value. **Put values together** makes one group of several |
| numbers | each value, ranges of one width, ranges with as many rows each, or your own limits |
| dates and times | steps of minutes, hours, days, weeks, months, quarters or years, also several at once such as 15 minutes; the weekday; the hour of the day |

### Ranges

- With the limits 20, 40 and 60 there are four ranges: under 20, 20 to under 40, 40 to under 60, and 60 or more. A value of exactly 20 belongs to 20 to under 40.
- Values outside your limits are not lost. They are in the first and the last range, and the page says how many.
- Ranges with as many rows each: the limits are found once and kept, so new rows fall into the same ranges.
- The new column is ordered from low to high, so charts and models know the order.

### Steps of time

- Each step has the name of its start: 08:00 holds everything from 08:00 to just before 09:00.
- Weeks begin on Monday. You can choose Sunday.
- If the column has a time zone, days and hours follow the clock there. In the night when the clocks go back, the hour that comes twice gives two rows.
- Steps without rows are left out. **Keep empty steps** adds them with 0 rows and blanks, not with zeros.
- First, last, change and trend work inside each step.

## Blanks

Rows without a value form a group of their own. Tick **Leave out rows without …** to drop them. The page says how many there are.

## Before you train a model

- A row that is named 08:00 holds what happened until 09:00. A model that has to answer at 08:00 must not see it.
- When you [match the summary by time](match-by-time.md) to other rows, that is taken care of: the row of 08:00 counts from 09:00. So a row at 09:30 gets the average of 08:00 to 09:00, and "hours since" is 0.5. Days and longer steps count from the next one.
- The limits of ranges with as many rows each were found from all rows, also later ones. Your own limits are safer.
- Test rows that you set aside stay out of the summary.
- A model of a summarized table takes summarized rows. Summarize the new rows the same way first, with `like`, and predict from that table.

## In code

```
ithax-ml group-by log machine "time=15 minutes" --measure speed=average,last --keep-empty time --save per_quarter
ithax-ml group-by log_may --like per_quarter --save per_quarter_may
```

Other ways to write a column: `age=18,40,65`, `"age=width 10"`, `"age=equal 4"`, `time=weekday`, `"time=hour of the day"`.

```python
p.group_by(
    "log",
    {"machine": "each", "time": "15 minutes", "temperature": [20, 40, 60]},
    save="per_quarter",
    measures={"speed": ["average", "last"]},
    own={"swing": "max(speed) - min(speed)"},
)
p.group_by(
    "log", {"time": {"unit": "hour", "empty": True}, "machine": {"together": {"old ones": ["a", "b"]}}}
)
p.group_by("log_may", like="per_quarter", save="per_quarter_may")
```

An [AI assistant](../assistants.md) can do this too. With "Results only" it hears nothing about groups of a few people.
