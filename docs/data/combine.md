# Combine tables

For anyone with more than one file. Open Data and then "Combine tables".

| You want | Choose | Example |
| --- | --- | --- |
| more facts about the same people or things | Add columns from other tables | results next to players |
| more rows of the same kind | Put tables under each other | a file per year |

1. Choose the table to start from. Its rows are the rows of the result.
2. Tick the tables to add. Each one appears as a box on the diagram, with a line to the table it belongs to. Tables of one kind, such as a table per year, share a box, because they are put under each other first.
3. Check the suggested lines. If you choose other columns and far fewer rows match, the page offers the suggested ones again. Columns are suggested if their names say the same (`nfl_id` and `nflId`, or `customer_id` and the `id` of customers) and their values occur in both tables. Prices and other decimals are never suggested, because they can be equal by chance.
4. Click a box to see how many rows match, examples of those that do not, and what the table adds.
5. Under "Try it on a sample", choose rows that you know. See below.
6. Save. This always makes a new table with all rows; your other tables stay as they are. The new table remembers its sources. When one of them changes, it shows "Update this table".

## Combine tables from different files

Import each one, then see [Combine tables](combine.md), or query them together. `-` reads the query from standard input.

```
ithax-ml query - --save sales_by_region < sales_by_region.sql
```

A result larger than memory allows is worked out on disk. A total that does not fit a 64-bit whole number is an error, never a rounded value.

## The diagram

Drag from a column to the one that holds the same thing in another table. Or click one and then the other, which also works with Tab and Enter. The × takes a line away. A table can be linked to an added one: games have no player number, but plays do, so games hang on the plays and pass their week on to the players. A second line between the same two tables means that both must match. A table without a line is left out, and the page says so. In step 3 you can do the same with lists instead of lines.

## Try it on a sample

The preview shows the first rows, random rows, or rows with certain values, such as `Ann` and `Bo` in `name`. Choose 100 to 10,000 rows. Averages and totals in the preview use all rows that belong to them, so they are the ones that will be saved. With "Keep them all", a sample shows several matches of each row. In Python:

```python
p.combine("players", "tracking_2024", sample={"rows": 500, "how": "random"})
p.combine("players", "tracking_2024", sample={"column": "name", "values": ["Ann", "Bo"]})
```

On the command line: `--rows 500 --random` or `--where name=Ann,Bo`.

## Several rows for one match

One player has thousands of tracking rows. Standard is to summarize them to one row per player: averages of numbers, and how many different games or plays. Tick other summaries on the page. A total or a number of rows that comes from a table further away is added up again, so the total of the order lines arrives as the total of the customer. Averages and most common values are not summarized a second time, because an average of averages is not the average of all lines. The page names what is left out and the way to get it: combine the order lines with the orders first, starting from the lines, then add that table to the customers. "Keep them all" repeats the row of the first table for each match. Totals of its columns are then too high, and the page warns you.

## Rows from later

When the first table has a date and a summary counts rows dated after it, the page says so. A model that has to answer on that date cannot know them. Then choose "A summary of the time before" and the two dates (`known_by` and `dated`), and only earlier rows count.

## Rows without a match

Rows without a match stay in with blanks, or are left out if you say so. Rows that exist only in the other table are never added.

## Values written differently

A number and a text are compared as numbers, so 7 and 007 are the same. For names, tick "Ignore capitals and spaces".

On the command line, `--on nfl_id` or `--on nfl_id=player` sets the match, `--measure s=average,highest` the summaries, `--every-row` keeps all rows, and `--matching` leaves out rows without a match. Without `--save` you only see the result.

Several kinds of tables work there too: `ithax-ml combine players plays games` finds a link for each. To set each link yourself, use Python:

```python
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

The query behind it is under "For experts: the SQL behind this". Use it as a start for your own.
