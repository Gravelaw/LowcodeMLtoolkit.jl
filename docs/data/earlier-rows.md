# Columns from earlier rows

A table of visits, sales or measurements often holds its own best inputs: the last value of the same patient, how it changed, and how long ago that was. One table is enough.

On **Data**, press **Combine tables**, then choose **Add columns from earlier rows**.

1. Choose what the rows have in common, such as the patient or the shop. It can be several columns.
2. Choose the date that says which row came first. A number that counts up works too.
3. Tick the columns to take, and what each row gets.
4. Look at the picture: it shows the rows of one patient, with what each of them got. Then save. The result is a new table.

| Each row gets | From the rows before it |
| --- | --- |
| the last value | or up to 10, side by side |
| the average of the last few | of as many as you say |
| the change | from the one before to the last |
| how long ago | since the last row |
| more figures | first value, change per day (a straight line), share of one label, and the average, lowest and highest of all |

- **Only what came before counts.** A row never sees itself, a later row, or another row of the same moment. Without a time of day, that is the same day.
- **The first row of each patient gets blanks,** not 0. An average over fewer rows than you asked for uses those that there are, and the page counts them.

## Earlier answers

The column that you want to predict is not taken by itself. If you tick it, the page asks how long after the date it is known, such as 30 days until a result is there.

A model may then learn from it only if the last rows by that date are the test rows, or if all rows of one patient stay together. Otherwise answers of test rows would reach the rows it learns from, and the [split](../model/test-rows.md#choose-the-split-that-matches-real-use) is refused.

The app follows such columns into copies, queries and other combined tables, and looks again when a model is trained. In a query, take the date or the patient along: where the app can't find them, or can't follow the query (`WITH`, subqueries in `FROM`), it refuses the split.

It can't see earlier answers that you work out yourself, with a window in SQL or in your own Python function. There, choose the right test rows yourself.

## Predict new rows

Choose **I have the original tables** on **Deploy**. The earlier rows are those in the project, and the new rows count for each other. If many new rows have no earlier ones, or time is missing between the two, the page says so.

A single row that is sent over HTTP must already hold these columns.

## In code

```python
p.combine(
    "visits",
    "visits",  # the table itself: its earlier rows
    on="patient",
    known_by="seen",
    measures={
        "hb": ["last", "change", "average_of", "slope"],
        "ward": ["share=north"],
        "seen": ["days_since"],
    },
    average_of=3,
    back="365 days",
    save="visits_earlier",
)
```

```
ithax-ml combine visits visits --on patient --in-time before --measure hb=last,change,average_of --average-of 3 --save visits_earlier
```

The measures `first`, `share`, `slope`, `change`, `average_of` and `days_since` also work for a summary of [another table in the time before](match-by-time.md).
