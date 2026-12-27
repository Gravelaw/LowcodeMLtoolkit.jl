# Time until something happens

Use this when the question is "how long until?": until a customer leaves, a machine fails, or a disease gets worse. Rows where it hasn't happened yet still count, up to the end of the time they were watched.

You need two columns: the **time** each row was watched, and the **event**, whether it had happened by then.

## From dates

If you have dates instead, name the start, the end (blank if it hasn't happened) and the day until which you know:

```
ithax-ml watched customers --start joined --end left --until 2025-01-01
```

In the browser: **Choose what to predict**, **My table has dates instead**.

## Compare groups, without a model

```
ithax-ml survival patients days worse --by arm
ithax-ml survival patients days worse --factors age,arm
ithax-ml survival patients days worse --by arm --table --moments 365,730
```

The first draws a Kaplan-Meier curve per group, with a log-rank test and how much longer it takes on average. The second says how much each factor speeds it up, others held equal (Cox). The third is a table for a paper.

```python
p.survival_curves("patients", "days", "worse", group="arm")
p.survival_factors("patients", "days", "worse", ["age", "arm"])
```

## Three questions to answer first

**Can something else end it?** After a death there is no relapse any more. Say so, or relapse looks more common than it is: `--happened relapse --ended-by died`.

**Are some rows older than your records?** If records begin in 2020, machines that failed before are missing, and the old ones you see are the strong ones. Name the day with `entry="2020-01-01"` in `p.watched`. This works for curves and factors, not yet for models.

**Who left early?** A curve is only right if those who were lost are like those who stayed. The app warns you if one group lost more, but it can't see why.

## Predict it

```python
import ithax_ml as ix

p = ix.create("trial", task="survival")
p.add("patients.csv", "patients")
p.roles("patients", days="target", worse="event", patient="id")
p.split("patients", positive="yes")
a = p.train("cox", at=365)
b = p.train("lightgbm", at=365)
p.compare(a, b)
p.predict(a, "new.csv", "risk.csv", output="both")
```

`at` is the time that chances are about, here "within 365 days". `within="study"` compares only patients of the same study.

| Model | What it does |
| --- | --- |
| `cox` | says how much each column speeds it up; a good first model |
| `lightgbm`, `xgboost` | trees, for curved patterns |
| `step_trees` | trees whose effects may change over time; needs 100 events or more |
| `stack` | combines them |

The answer is a risk (2 is twice as often as the average row), the chance by `at`, and the time by which it is more likely than not.

## Read the scores

**Concordance** is the share of pairs where the model names the one where it happens first: 0.5 is guessing, 1 is perfect. It says nothing about the chances. For those, the **Brier score** must be below that of one curve for all.

If a check says that an effect changes over time, one hazard ratio doesn't describe it. Look at the curves, or try `step_trees`.

## Machines that are already running

Ask for the chance from now on. Name the column with the age, and how far to look ahead:

```
ithax-ml score --run 1 --in now.csv --out next.csv --since age --ahead 2
```

Give the other columns as they were at the start of each row, not as they are today.

## A smooth curve

`--smooth` lays a Weibull or log-normal curve over the steps, and says when 10% have failed. Beyond the time you watched, it is a guess.

## Limits

Columns that change over time can't be used, nor random survival forests.
