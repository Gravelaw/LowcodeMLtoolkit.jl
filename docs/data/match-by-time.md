# Match by ID and time

A machine logs its speed every second, and the laboratory measures one sample of a product now and then. A patient has a visit every week and a blood test every few months. Both tables name the product or the patient, but not at the same moments. Link them by that ID, and the page asks which rows of the other table count:
| Your data | Choose | Looks ahead |
| --- | --- | --- |
| a result stays true until the next one: laboratory values, prices, a stage, a setting | The last one known by then | no |
| the other table is recorded much more often: a log per second beside one result per hour | A summary of the time before | no |
| two records of the same moment whose clocks differ a little, or visits planned for a certain day | The nearest in time | yes |
| the other table has a start and an end: batches, shifts, treatments | The period around the row | if the values were only known at the end |
The app suggests one of the first two if both tables have dates and several rows for an ID. If each product has one result that came in the middle of its log, the app suggests the first, so the time before it stays blank. If you keep the result on all rows, the app says how many got it too early. It does not matter if the records are seconds, weeks or uneven times apart.
- **Values never come from another ID.** A product without a sample stays blank, and so does the time before its first result. The page counts both, and draws them. It also says how many rows of the other table are not used because they came too late, and the saved table keeps that sentence.
- **When.** Choose the date on which the result was there, not the one on which the sample was taken. If only the time of the sample is known, type how much later the result came under "More about the time". For days without a time, the same day is the same moment: they count from the next day, unless you tick "The same day counts too".
- **How old a value may be.** Without a limit, a result from last year still counts. The page says how far apart results usually are and suggests a limit. Columns that change at different speeds can have limits of their own. "Add a column with its age" shows a model, and you, how old each value is.
- **Only the time in common.** Tick "They only share the time" if the other table has no ID, such as the weather or one sensor for the whole hall.
p.combine("log", "lab", repeats="latest", back="8 hours", save="log_with_lab")
p.combine("log", "lab", dated="sampled_at", delay="2 hours", back_of={"ph": "1 hour"})
p.combine("lab", "log", repeats="summary", known_by="sampled_at", back="1 hour")
p.combine("lab", "log", known_by="sampled_at", rows_back=20)
p.combine("log", "weather", on=[], repeats="latest")
On the command line: `ithax-ml combine log lab --in-time latest --back "8 hours"`. The other choices are `nearest`, `period --until ended_at` and `before`, and `--time-only` leaves the ID out.

## Summaries of the time before

Each row gets a figure over the rows of the other table that came before it, not at the same moment: number of rows, average, total, lowest, highest, median, spread, how many different, most common, and `last`, the most recent value. A row with a date and nothing before it gets the number 0 and a blank average. A row without a date gets blanks, because nobody can say what was known then. The page says how many rows of the other table count for no row at all.

```
p.combine("patients", "visits", repeats="summary", known_by="admitted", dated="visited", back="90 days",
          measures={"lab": ["average", "last"]}, save="ready")
```

All of these take seconds for a million rows and a million visits, except the most common value. That one compares pairs of rows, and is refused above 100 million of them.

## The last rows side by side

An average hides the order: a temperature that climbs and one that falls can have the same one. Under "A summary of the time before", tick "The last ones" for a column and say how many. Each row then gets `speed_back_1` for the last one before it, `speed_back_2` for the one before that, and so on, up to 100, with columns that say how long ago each one was. A row with fewer of them gets blanks. Rows from later never count. Every model can use these columns, and a drawn network can read them in order with the block "Readings over time". In Python: `rows_back=20`, on the command line `--in-time before --rows-back 20`. The measure is called `rows_back`, while `last` gives only the most recent value.

## Fill blanks from the other table

If both tables have the column, tick it under "Fill their blanks, and add no second column". Only blanks get a value, from the same ID. A value that is there is never changed, and the page says how many differ. In Python: `fill=["sex", "birth_year"]`. If the value is in another row of the same table, fill it there with the cleaning step "Fill blanks from other rows". An average over all patients or products is a guess about somebody else, so use it last.

## If a model learns from the result

- **To predict from laboratory values**, start from the log and take the last result known by then. At the moment of a prediction, the model has the same.
- **The answer itself never comes from the same moment.** A value of the same moment may be used, because a measurement is often entered together with the row. But if the other table also holds the target of your first table, or a column made from it, only another moment counts for that column. Where dates have no time of day, a day is one moment. The page says so. That also holds for what a typed query computes from the target, such as `round(y / 10)`. A column from another file that is almost the target (a likeness of 0.95 or more) is named, and you decide whether to keep it. If a query, a fix or a copy chose its rows by the target, such as `WHERE y > 55`, no row of the same moment counts at all, and neither the age nor the number of rows is added, because they can tell the answer too, also from a row of another moment. The columns are still added, but whether one is blank can tell the answer as well. So the page warns you, and training names them until you give them the use Not used or say that they are known by then. A match without time only warns about such columns and tables, because nobody can say there what was known by then.
- **To predict the laboratory value itself**, start from the laboratory table, one row per result, and add a summary of the log before the *sample* was taken. If you start from the log, one result stands on thousands of rows. The app warns you, because the model then finds its answers again among the test rows.
- **Give the ID the use "Group"** when you set test rows aside, so all rows of one product or patient are on one side. If tables only share the time, use "Time". The app says so if you forget it. An ID with many rows still counts more in the training and in the scores than one with few.
- **New rows** have to be combined in the same way: `p.combine("log_may", "lab_may", like="log_with_lab", save="may")`, or `--like log_with_lab`. A saved model names the rule for each such column in its card, in its manifest and under `/v1/schema`. A single row that is sent over HTTP or a stream must already hold the last known value.
- **Statistics** count rows. Ten thousand rows with one result are still one result, so compare results in the laboratory table.
- **Forecasts** can use laboratory values with the use "known only afterwards" (`until_now`): the model sees the last known one and its age.

## What is left out, and why

Straight lines between two results use a later one, so a model would know the future. Gaussian processes and state-space models give a value with a range for every moment. They need many results for each ID and assumptions about how the value moves, and they too lean on later rows unless they are fitted again for each moment. If you need them, make the column elsewhere and import it. For a picture, "Fill from the row before or after" draws a straight line between two values.
Further reading: [tables as of a moment](https://docs.databricks.com/aws/en/machine-learning/feature-store/time-series), [`merge_asof` in pandas](https://pandas.pydata.org/docs/reference/api/pandas.merge_asof.html), [pitfalls with laboratory and process data](https://arxiv.org/pdf/2211.06440), [visit windows in clinical studies](https://onbiostatistics.blogspot.com/2018/12/visit-window-for-longitudinal-studies.html?m=1), [Gaussian processes and simpler ways compared](https://pmc.ncbi.nlm.nih.gov/articles/PMC6561479).
