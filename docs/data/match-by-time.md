# Match by ID and time

A machine logs its speed every second, and the laboratory tests a sample now and then. Both name the product, but not at the same moments. Link the tables by that ID in [Combine tables](combine.md), and choose which rows count:

| Your data | Choose | Sees the future? |
| --- | --- | --- |
| A result holds until the next one: laboratory values, prices, a setting | The last one known by then | no |
| The other table is much more frequent: a log beside one result per hour | A summary of the time before | no |
| Two records of the same moment, with clocks that differ | The nearest in time | yes |
| The other table has a start and an end: batches, shifts, treatments | The period around the row | if values were only known at the end |

Values never come from another ID. A product without a result stays blank, and so does the time before its first one.

## Three settings to check

- **When it was known.** Choose the date on which the result was there, not the date of the sample. If you only have the latter, enter the delay under **More about the time**.
- **How old it may be.** Without a limit, last year's result still counts. The page suggests one.
- **The same day.** Without a time of day, a result counts from the next day, unless you tick **The same day counts too**.

If the tables share only the time, such as the weather, tick **They only share the time**.

## Summaries and the last few rows

A summary gives each row the number, average, total, lowest, highest, median, spread, most common or last value of the rows before it.

An average hides the order. **The last ones** puts the most recent values side by side: `speed_back_1`, `speed_back_2` and so on, up to 100.

## If a model learns from the result

- **To predict from laboratory values**, start from the log and take the last result known by then.
- **To predict the laboratory value**, start from the laboratory table, and add a summary of the log before the sample. The other way round, one result stands on thousands of rows and the model finds its answers again among the test rows.
- **Use the ID as [Group](../model/test-rows.md#say-what-each-column-is-for)**, so all rows of a product are either training or test rows.
- **Combine new rows the same way**: `--like log_with_lab`.
- **For statistics**, use the laboratory table. Ten thousand rows with one result are still one result.

If a column could give the target away, the app leaves out values of the same moment or asks you. If one ID has two different rows at the same moment, the lower one in the file counts, and the page says so.

## In code

```python
p.combine("log", "lab", repeats="latest", back="8 hours", save="log_with_lab")
p.combine("log", "lab", dated="sampled_at", delay="2 hours", back_of={"ph": "1 hour"})
p.combine("lab", "log", repeats="summary", known_by="sampled_at", back="1 hour")
p.combine("lab", "log", known_by="sampled_at", rows_back=20)
p.combine("log", "weather", on=[], repeats="latest")
p.combine("log_may", "lab_may", like="log_with_lab", save="may")
```

```
ithax-ml combine log lab --in-time latest --back "8 hours"
```

`--in-time` also takes `nearest`, `before` and `period`. `fill=["sex"]` fills blanks of a column that both tables have, instead of adding a second one.
