# Blanks (missing values)

See where values are missing and why, and choose how models fill them.

## Where are they, and why?

On **Explore**, ask **Where are the blanks?**. Columns that are blank in the same rows share one line, and below stands what goes with them: "income is blank for 31 of 100 rows with age over 60, for 6 of 100 under 30". Filling those with the average would make the older people look like everyone else.

**Clean this table**, then **Blanks**, shows the same picture with **What to do…** for each line: leave them, let models fill them, mark them with a yes/no column, leave the columns or rows out, or type a value.

```
ithax-ml blanks customers
```

## Let models fill them

**Fill blanks by statistics…** suggests a way for each column. It hides some known values and guesses them. An estimate from other columns is used only if it is clearly better than the average. Otherwise the shape of the column decides:

| Column | Filled with |
| --- | --- |
| Other columns predict it well | an estimate from them |
| Numbers with a long tail | the middle value |
| Numbers spread evenly | the average |
| Two values | the most common one |
| Labels | "missing" stays an answer of its own |

```python
p.suggest_fills("passengers")
p.prep("passengers", {"numeric_missing": "auto"})
```

The table keeps its blanks. Each model learns the fills from its own training rows, so test rows stay out of it. Tree models take the blanks as they are.

If you know what a blank means, such as 0 orders, type it with the [`fill` step](clean.md#in-python).
