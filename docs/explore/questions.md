# Ask questions about a table

Start with an overview, then look at single columns and at what goes together.

Start with `ix.create("study")`. The task is then `analysis` and you never meet a model.

```python
import ithax_ml as ix

p = ix.create("study")
p.add("titanic.csv", "passengers")
p.profile("passengers")
```

## What is in it?

Explore opens on an overview of the table: up to eight findings, each with how sure it is and a link to the next step, then every column with its values and blanks, then the columns that go together. All other questions stand at the left. Choose a column under "What do you want to understand?" and what goes with it comes first. A finding you do not need can be set aside; it comes back when the table changes and the finding does too.

How strongly two columns go together is a number from 0 to 1 that means the same for numbers and labels. Up to 0.1 is not listed, and from 0.3 on it is called clear. Of the pairs that are listed, at most about one in twenty is chance. What goes together is not always a cause, and testing a listed pair on the same rows does not confirm it. In a project that predicts, nothing is compared with the target until test rows are set aside.

At most one question stands above the findings, such as "Do the rows with the same customer_id belong together?". Your answer changes the findings, and "Not now" puts the question away until the table changes.

Of a table with more than 20,000 rows, the first findings come from 20,000 rows picked at random and say so. The exact ones take their places when they are ready. Links come from up to 100,000 rows, and shares, averages and counts from all rows. An overview does not wait for a training that is running.

```python
p.overview("customers", understand="churned")
```

On the command line it is `ithax-ml overview customers --understand churned`, with `--all` for more than five findings.

## The overview next month

When the rows of a table were replaced, for example by next month's file, the overview has a part "Since the last overview". It says which findings changed, are new, are gone, or are the same within chance. A link counts as changed only when its strength moved by more than chance, and one that was just too weak to be listed before is not called new. The same holds for counts of rows, such as blanks, values far from the others or a rare outcome. Several rows of one person are alike, so they count for less than as many people would. Findings that compare two months are left out, because they are about other months each time. If other test rows were set aside, findings about the target are left out. With several earlier overviews, "Compare with" chooses one. The same with `p.overview_since("customers")` or `ithax-ml overview customers --since`.

- **Only some rows.** Write a formula beside "Only rows where", such as `region == "West"`. Every finding then says which rows it is about. In Python it is `where=`, on the command line `--where`.
- **Is it the same in every group?** Some links turn round or nearly vanish once rows are compared only with others of their own group or time. Big hospitals treat the worst cases, so a good treatment can look bad. Such a link says so: "Turns round inside each region". The app cannot know which of the two figures is the right one for your question.
- **What could you predict?** A table without a target lists up to five columns that a model could learn, each with the reason.

## Summarize

Each row shows how many records are behind the figure. Write a date column as `signup:month` to group it by month, and as `signup:weekday` or `signup:hour` to put the same weekdays or hours of all dates together. A chart draws a date from its first to its last period, with a gap where there are no rows, and hollow points where the first or last period is not complete. A date and a label together make one line per label: the largest three, with the others named below. Codes such as 999 and different spellings of one label are named above the chart.

```python
p.summarize("passengers", ["Pclass", "Sex"], value="Survived", how="mean")
```

## One column, or two

Every column name opens "How is a column spread?". Below the chart are its blanks, its odd values, the five columns that go with it most and how it changed over time. With a second column you read how strongly the two go together and whether that may be chance. In Python: `p.about("customers", "age", "income")`, on the command line `ithax-ml about customers age income`.

## What stands out for this number?

Choose a number, or the number of rows, and how many full months to look at. You get how it changed against the months before or the same months of last year, the group of rows that moved it most, and its largest groups. A month that is not complete is left out, because half a month always looks like a fall. With several rows per customer, an average is judged by how many customers it rests on, not by its rows.

```python
p.stands_out("sales", "amount", months=3, against="year")
```

```
ithax-ml stands-out sales amount --months 3 --against year
```

## Explain why a number changed

Give two filters. The change is split into *mix* (more rows in a group that differs from the average) and *rate* (the group itself changed). The parts add up to the total.

Add `how="sum"` to explain a total: it is split into more or fewer rows and a different average. Dates in filters are plain text, such as `day >= "2024-03-01"`, or `date("2024-03-01")`. `p.last_periods("sales")` gives the filters for the last two full months, and the months, quarters and years to choose from.

```python
r = p.explain_change("passengers", "Survived", "Embarked == 'S'", "Embarked == 'C'", ["Pclass", "Sex"])
print(r["sentence"])
```

This shows where a change happened. It does not prove the cause.

## See everything at once

A clustermap colours a table of numbers and puts alike rows and columns side by side. On the Explore page, choose it under "Kind of chart".

```python
p.clustermap("passengers")  # which numbers move together
p.clustermap("passengers", method="strength")  # labels too, from 0 to 1
p.clustermap("passengers", by="Pclass")  # how groups differ, in standard deviations
```

It describes the rows and tests nothing. Test a pair that matters with `p.relate`. On the command line: `ithax-ml clustermap passengers --by Pclass`.
