# Blanks (missing values)

See where values are missing and why, and choose how models fill them.

## Where are they, and why?

1. On **Clean this table**, open **Blanks**. Columns that are blank in the same rows share one line.
2. Read what goes with them: "income is blank for 31 of 100 rows with age over 60, for 6 of 100 under 30". Filling those with the average would make the older people look like everyone else.
3. Press **What to do…**: leave them, let models fill them, mark them with a yes/no column, leave the columns or rows out, or type a value.

On **Explore**, **Where are the blanks?** shows the same. On the command line: `ithax-ml blanks customers`.

## Let models fill them

**Fill blanks by statistics…** hides some known values, guesses them, and suggests a way for each column:

| Column | Filled with |
| --- | --- |
| Other columns predict it clearly better than the average | an estimate from them |
| Numbers with a long tail | the middle value |
| Numbers spread evenly | the average |
| Two values | the most common one |
| Labels | "missing" stays an answer of its own |

```python
p.suggest_fills("passengers")
p.prep("passengers", {"numeric_missing": "auto"})
```

The table keeps its blanks. Each model learns the fills from its own training rows, so test rows stay out of it. Tree models take the blanks as they are.

If you know what a blank means, such as 0 orders, choose **Fill in one value by hand…**. To take the value from the row before, see [Fill blanks from other rows](clean.md#fill-blanks-from-other-rows).
