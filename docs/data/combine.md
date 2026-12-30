# Combine (join) tables

| You want | Choose | Example |
| --- | --- | --- |
| more facts about the same people or things | **Add columns from other tables** | results next to players |
| what was known from the rows before | **Add columns from earlier rows**: [how](earlier-rows.md) | the last value of the same patient |
| more rows of the same kind | **Put tables under each other** | a file per year |
| visits in rows instead of columns | **Turn columns into rows, or back**: [how](reshape.md) | `visit_1` to `visit_40` |

## Add columns from other tables

1. On **Data**, press **Combine tables** and choose **Add columns from other tables**.
2. Under **Start from**, choose the table whose rows you want to keep.
3. Tick the tables to add. The app suggests which columns match and draws a line with the share of rows that do.
4. Is the line wrong? Press its × and drag from one column to the other.
5. Read the sentence below the diagram: how many rows find a match, and how many stay without one. The page also shows the result.
6. Give the table a name and press **Save as a new table**.

![The table customers is linked to orders on customer_id with a match of 95%. 2,284 of 2,400 rows find a match.](../images/combine-light.png)

When a source changes, press **Update this table**.

## Several rows for one match

One customer has many orders. By default they are summarized to one row per customer, with averages and counts. **Choose what to calculate** has other summaries.

- **Keep them all** repeats the customer for each order. Totals of the customer's columns are then too high, and the page warns you.

## Rows without a match

- They stay, with blanks. You can leave them out instead. Rows that exist only in the other table are never added.
- Below the picture of what matches, you can open these rows and keep them as a table.
- If one column holds numbers and the other text, 7 and 007 count as the same. If both hold text, they don't. For names, tick **Ignore capitals and spaces**.
- **Look for nearly the same names…** finds pairs such as `Acme Ltd.` and `Acme Ltd`. Nothing is ticked for you, because names one letter apart can be two companies. Ids and codes are refused.

```
ithax-ml combine sales customers --suggest-names
ithax-ml combine sales customers --same "Acme Ltd.=Acme Ltd" --save sales_by_city
ithax-ml combine sales customers --unmatched first --save left_over
```

The app remembers how you matched two tables, and starts with that next time.

## Tables under each other

If one file says `Qty` and the next `Quantity`, the page asks whether they are the same. If a column holds numbers in one table and text in the other, choose **Read as numbers** or **Keep as text**. A text that is no number becomes blank.

```
ithax-ml combine jan feb --stack --rename feb.Quantity=Qty --read amount=number --save year
```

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
