# Combine (join) tables

On **Data**, press **Combine tables**.

| You want | Choose | Example |
| --- | --- | --- |
| more facts about the same people or things | Add columns from other tables | results next to players |
| more rows of the same kind | Put tables under each other | a file per year |

1. Choose the table to start from. Its rows are the rows of the result.
2. Tick the tables to add. Each appears as a box, with a suggested line to the column it shares.
3. Click a box to see how many rows match, and examples of those that don't. To change a match, drag from one column to another. The × removes a line.
4. Look at the preview, on random rows or on rows you know.
5. Save. The result is a new table. When a source changes, press **Update this table**.

## Several rows for one match

One customer has many orders. By default they are summarized to one row per customer, with averages and counts. Tick other summaries as you need them.

**Keep them all** repeats the customer for each order. Totals of the customer's columns are then too high, and the page warns you.

An average of averages is not the average of all lines, so the app doesn't offer it. Combine the two detailed tables first, then add the result.

## Rows without a match

They stay, with blanks. You can leave them out instead. Rows that exist only in the other table are never added.

If one column holds numbers and the other text, 7 and 007 count as the same. If both hold text, they don't. For names, tick **Ignore capitals and spaces**.

## Don't let a model see the future

If a model has to answer on a certain date, only earlier rows of the other table may count. The page says when later ones do. Choose **A summary of the time before**: see [Match by time](match-by-time.md).

## In code

```
ithax-ml combine players plays --on nfl_id --measure s=average,highest --save wide
```

Without `--save` you only see the result. In Python you can set each link:

```python
p.combine("players", "tracking_2024", sample={"rows": 500, "how": "random"})
p.combine(
    "players",
    [],
    save="wide",
    links=[
        {"tables": ["plays"], "on": [["nfl_id", "nfl_id"]], "repeats": "summary"},
        {"tables": ["games"], "to": "plays", "on": [["game_id", "game_id"]]},
    ],
)
```

**For experts: the SQL behind this** shows the query, as a start for [your own](sql.md).
