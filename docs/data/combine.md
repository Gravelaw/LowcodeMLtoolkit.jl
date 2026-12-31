# Combine (join) tables

| You want | Choose | Example |
| --- | --- | --- |
| more facts about the same people or things | **Add columns from other tables** | results next to players |
| what was known from the rows before | **Add columns from earlier rows**: [how](earlier-rows.md) | the last value of the same patient |
| more rows of the same kind | **Put tables under each other** | a file per year |
| one row for each machine, hour or age group | **Summarize one table**: [how](summarize.md) | a log per hour |
| visits in rows instead of columns | **Turn columns into rows, or back**: [how](reshape.md) | `visit_1` to `visit_40` |

## Add columns from other tables

1. On **Data**, press **Combine tables** and choose **Add columns from other tables**.
2. Under **Start from**, choose the table whose rows you want to keep.
3. Tick the tables to add. Each appears as a box, with a line to the column it shares and the share of rows that match.
4. Is the line wrong? Press its × and drag from one column to the other.
5. Read the note beside each table: how many rows find a match, what needs a look, and what you can do. **Details** shows examples of IDs and the rows without a match.
6. Look at the preview of the result.
7. Give the table a name and press **Save as a new table**.

![The table customers is linked to orders on customer_id with a match of 95%. 2,284 of 2,400 rows find a match.](../images/combine-light.png)

When a source changes, press **Update this table**.

## Several rows for one match

One customer has many orders. By default they are summarized to one row per customer. **How to summarize** has one line for each column, with a suggestion that fits it: an average for a number, the most common value for a code. The × removes a summary, and **+ Add** opens the others:

| Summary | What it gives |
| --- | --- |
| average, median, total, lowest, highest, spread | the usual figures of a number |
| percentile, middle half, range | 90 is the value that nine of ten stay below; the middle half is the distance between the quarters |
| share above, share below | how many of the values lie beyond a limit |
| first, last, last change, change from first to last, trend | what happened over time, by the date or number that the menu names. The trend is the change per day |
| most common, how many different, share of one label, ever, never | for labels, and for yes or no |
| earliest, latest, days between | for dates |
| how many values, share blank | how complete the column is |

Type under **Find a summary** to see also those that don't fit, and why. Tick several columns to change them together.

If two rows of a customer have the same last date, the lower one in the table counts. The page says for whom.

### Your own summary

In the same menu you can write one in DuckDB SQL, such as `max(price) - min(price)`, `sum(price) / count(*)` or `avg(price) FILTER (WHERE paid)`. It gives one value for each customer. Mistakes are marked while you type. **Try on 5 customers** shows the rows that went in beside the value that came out, and how many customers get a blank. **Save for all projects** keeps it for later.

It can only calculate with the columns of that table. Files, other tables and functions that give another value each time, such as `random()`, are refused.

### A new column from an equation

**New column from an equation**, beside the result, calculates with the columns of the result: `last_weight / height ** 2`. It uses the [formulas](columns.md) of the cleaning page. A blank in one part, or a division by zero, gives a blank, and the page counts them.

Summaries and equations are kept with the table. **Update this table**, pipelines and predictions work them out again. The log names each one and who wrote it.

### All rows instead

**Keep them all** repeats the customer for each order. Totals of the customer's columns are then too high, and the page warns you.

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

Without `--save` you only see the result. With your own summary and an equation:

```
ithax-ml combine patients visits --on id --measure weight=last,percentile=90 --order day --own "swing=max(weight) - min(weight)" --equation "bmi=last_weight / height ** 2"
```

```python
p.try_summary("patients", "visits", "max(weight) - min(weight)", on="id")
p.combine(
    "patients",
    "visits",
    save="wide",
    on="id",
    measures={"weight": ["last", "percentile=90"]},
    order="day",
    own={"swing": "max(weight) - min(weight)"},
    equations={"bmi": "last_weight / height ** 2"},
)
```

An [AI assistant](../assistants.md) can propose summaries and equations too. You see their text and say yes before the table is saved.

In Python you can also set each link:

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
