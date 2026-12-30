# Ask questions about a table

1. Open **Explore** and choose the table at the top right.
2. Read the overview, or choose a question on the left. The search above them also knows names such as t-test or Kaplan-Meier.
3. Choose the columns. The answer comes in words, with a chart.
4. Press **Add to report** to keep it.

If you never want to predict anything, choose **Answer questions about data** as the purpose of the project (`ithax-ml create study`), and you never meet a model.

## What is in it?

The overview shows up to eight findings, each with how sure it is and a link to the next step. Choose a column under **What do you want to understand?** to see first what goes with it.

- **Strength.** How strongly two columns go together is a number from 0 to 1. From 0.3 it is called clear.
- **Only some rows.** Write a condition beside **Only rows where**, such as `region == "West"`.
- **Same in every group?** Big hospitals treat the worst cases, so a good treatment can look bad. If a link turns round inside each group, the overview says so.
- **Not proof.** What goes together is not always a cause, and testing a finding on the same rows doesn't confirm it.

```
ithax-ml overview customers --understand left
ithax-ml overview customers --since               # what changed since the last overview
```

## What stands out for this number?

Choose a number and how many full months to look at. You see how it changed, the group that moved it most, and its largest groups. An unfinished month is left out.

```
ithax-ml stands-out sales amount --months 3 --against year
```

## Why did a number change?

Compare two sets of rows. The change is split into *mix* (more rows in a group that differs) and *rate* (the group itself changed). The parts add up to the total.

```python
r = p.explain_change("passengers", "Survived", "Embarked == 'S'", "Embarked == 'C'", ["Pclass", "Sex"])
print(r["sentence"])
```

Add `how="sum"` to explain a total. Write dates as text: `day >= "2024-03-01"`. This shows where a change happened, not why.

## Summarize

```python
p.summarize("passengers", ["Pclass", "Sex"], value="Survived", how="mean")
```

Dates can be grouped: `signup:month`, `signup:weekday`, `signup:hour`.

## One column, or two

Every column name leads to how it is spread, its blanks and odd values, and what goes with it. Add a second column to see how strongly the two go together.

```
ithax-ml about customers age support_calls
```

## See everything at once

A clustermap puts similar rows and columns side by side. Choose **Correlation clustermap** under **Kind of chart**.

```python
p.clustermap("passengers")  # which numbers move together
p.clustermap("passengers", method="strength")  # labels too
p.clustermap("passengers", by="Pclass")  # how groups differ
```
