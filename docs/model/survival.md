# Time until something happens

Use this when the question is "how long until?": until a customer leaves, a machine fails or a disease gets worse. For some rows it has not happened yet. They still count, until the end of the time they were watched. Two columns say this: the **time** each row was watched, and the **event**, whether it had happened by then.

## Dates instead of a time

Give the day it started and the day it happened, which is blank where it has not happened yet. Also say until when you know about the others: one day for all, such as the day the data was taken, or a column with the day each was last seen. The app then makes both columns:

```python
p.watched("customers", "joined", "left", "2025-01-01")  # days_watched and has_left
p.watched("visits", "first", "relapse", "last_visit", unit="months")
```

Without the last answer it only tells you what it would make, and proposes the latest date in the table. The two columns are cleaning steps, so you can undo them, and the days themselves are then no inputs, because they give the answer away. When you add a newer file, the app asks for the new day first. In the app, choose "My table has dates instead" in "Choose what to predict".

## Rows that are older than your records

Your records begin in 2020, but some machines were built in 2005. Those that failed before 2020 are in no file, so the old ones that you see are the strong ones, and a plain curve looks too good. Say when the records begin, with `entry="2020-01-01"` in `watched`. Each row then counts only from the age it had on that day. With a column of your own, use `survival_curves(..., entry="age_at_start")`. When very few rows are watched at the beginning, the app says so, and `after=2` begins the curves later. If every row was watched from its start, say `from_start=True`. Until you answer, the question stands under each curve, at the test rows and in each run. This works for curves and for the factors, not yet for training a model.

## Something else can end it

After a death there is no relapse any more, and after a transfer no discharge. When the event column has three or more values, the app asks what each one means: it happened, something else ended it, or still going. Then there is one line per outcome and one for "nothing yet", which add up to 100%. Counting such rows as "not yet" would make the outcome look more common than it is.

```python
p.survival_curves("patients", "days", "end", happened="relapse", ended_by="died")  # remembered for the table
```

A hazard ratio then says how fast it happens among those still going, not how many get it in the end. When other outcomes end more than 5% of the rows, most models say who comes first but give no chances. Trees that let effects change (`step_trees`) learn every outcome, so they give both. Rows that came into view later cannot be combined with this yet.

## How much longer, on average?

With groups, the answer also says how much longer it takes in one group, up to a moment that all groups reach (choose another with `upto=24`). When the effect changes over time, this comes first, because one hazard ratio does not describe it. With three to ten groups, every pair is compared, and p is adjusted for the number of pairs.

## A smooth curve

`p.survival_curves("pumps", "hours", "failed", smooth="best")` lays a smooth curve over the steps: Weibull or log-normal, whichever fits better. It says when 10% have failed, and with Weibull if failures become more frequent with age (a shape above 1) or are early faults that die out (below 1). Two pictures show if it fits: the curve over the steps, and points that should lie on a straight line. Where it leaves the range of the steps, the answer warns you not to read figures from it. With a smooth curve, `at` may lie beyond the time watched, up to ten times as far. There the line is dashed and is a guess: the answer says what the other of the two curves gives, and they can lie far apart. Each group gets a curve of its own. On the page: "With a smooth curve" under Options. On the command line: `--smooth`.

## A table for a paper

`p.survival_table("patients", "days", "worse", "arm", moments=[365, 730], adjust=["age", "stage"])` makes one row per group: rows, events, how long they were watched, the time by which half had it, the share by up to three moments, and hazard ratios against the first group, alone and with the columns of `adjust` held equal. All have 95% ranges, and each figure is the one that the other two questions give. On Explore it is "How long, as a table for a paper?", and "Add to report" keeps it. `ithax-ml survival patients days worse --by arm --table --moments 365,730 --factors age,stage` prints it to paste.

## Who left before the end?

A curve is only right when those who were lost are like those who stayed. The app compares the groups and tells you when one lost more rows than the others. It cannot see whether the ones at high risk leave. If rows are only seen at visits, say how many days lie between two of them, such as `visits=90`. A row then counts as lost only when a whole visit is missing.

```python
import ithax_ml as ix

p = ix.create("trial", task="survival")
p.add("patients.csv", "patients")
p.survival_curves("patients", "days", "worse", group="arm")  # no model needed

p.roles("patients", days="target", worse="event", patient="id")
p.split("patients", positive="yes")  # the value of `worse` that means it happened
a = p.train("cox", at=365, within="study")
b = p.train("lightgbm", at=365, within="study")
p.compare(a, b)
p.final_evaluation(a)
p.predict(a, "new.csv", "risk.csv", output="both")
```

In the app, choose "Predict how long until something happens" as the purpose, then the two columns in "Choose what to predict".

- **`at`** is the time that chances are about, such as "within 365 days". Without it, the app takes the time by which it had happened in half of the cases.
- **`within`** compares only rows that share a value, such as patients of one study. The score is then worked out per study and averaged.

| Model | What it does |
| --- | --- |
| `baseline` | gives every row the same curve; always scored next to the others |
| `cox` | says how much each column speeds it up. A good first model |
| `lightgbm`, `xgboost` | trees that learn from the same likelihood, for curved patterns |
| `step_trees` | trees whose effects may change over time, for parts that fail early beside parts that wear out. Slower |
| `stack` | combines them |

## When effects change over time

The other models give every row the same curve, moved up or down, so no row can start safer than another and end worse. `p.train("step_trees", at=365)` cuts the time into 12 steps (`steps`, 5 to 40) and learns the chance of each step. Its chances are corrected on training rows that it had not seen. On made-up data with 2,000 rows, its Brier score was about 0.013 better than that of Cox regression where effects turned around, and 0.003 worse where they stayed the same. So compare it by the Brier score, and with fewer than 100 events use Cox regression. It has no hazard ratios, because there is no single one. Its risk, and the reasons for a row, are about what gathers until `at`.

## Read the scores

The concordance is the share of pairs of rows where the model names the one where it happens first: 0.5 is guessing, 1 is perfect. It says nothing about the chances. For those, see the Brier score, which must be below that of one curve for all, and the charts of what was said beside what happened.

## Predictions

Predictions are a risk (2 is twice as often as for the average row), the chance that it has happened by `at`, and the time by which it is more likely than not. That time is blank when the chance stays below one half.

## Rows that are already under way

For machines that have been running for some years, ask for the chance from now on. Name the column with how long each one has been there, and how far to look ahead:

```python
p.predict(
    a, "machines_now.csv", "next.csv", since="age", ahead=2
)  # the chance to fail within the next 2 years
```

The answer is in the unit of the time column. Give the other columns as they were at the start of each row, not as they are today. The answer is blank for a row where that goes beyond the longest time in the training rows. In the app, answer "Have the new rows already been running for a while?" on the Deploy page. An exported model, the HTTP service and a stream take `--since age --ahead 2`.

- A column that is only known later, such as the number of visits, gives the answer away. The app asks about columns that go with the outcome too well.
- When something else can make the event impossible, such as death before a relapse, say so (`ended_by`). Otherwise the chances come out too high.
- A hazard ratio is an average over time. When the check says that an effect changes, look at the curves.
- Not here: columns that change over time, and random survival forests.

On the command line: `ithax-ml survival patients days worse --by arm`, `ithax-ml survival patients days end --happened relapse --ended-by died`, `ithax-ml survival patients days worse --by arm --upto 24`, `ithax-ml survival patients days worse --factors age,arm`, `ithax-ml watched customers --start joined --end left --until 2025-01-01`, `ithax-ml score --run 1 --in now.csv --out next.csv --since age --ahead 2`, `ithax-ml split patients --positive yes` and `ithax-ml train cox --at 365 --within study`.
