# Regression

A regression shows what goes with an outcome while the other factors are held equal. On **Explore**, choose **What goes with an outcome, all else equal?**, then the outcome and the factors.

```python
p.regression("passengers", "Survived", ["Age", "Sex", "Pclass"])
```

```
ithax-ml test regression passengers Survived Age Sex Pclass
```

A label is compared with placebo, control, none or no if it has one of these, else with its most common value. Choose another with `references={"Sex": "male"}`.

## Say what the outcome is

| Outcome | In Python | You get |
| --- | --- | --- |
| An amount, or yes or no | nothing to add | differences, or odds ratios |
| A count, such as falls or orders | `model="poisson"` | how many times as many |
| A count that varies widely | `model="negative_binomial"` | the same. A check proposes it |
| 3 to 10 steps, such as mild to severe | `model="ordered", order=["mild", "moderate", "severe"]` | odds of a higher step |
| An amount with a few rows far from the rest | `model="huber"` | far rows count less, beside the usual answer |

If counts were watched for different times, name that column: `exposure="days"`.

```
ithax-ml test regression stays falls arm --model poisson --exposure days
ithax-ml test regression stays severity arm --model ordered --order mild,moderate,severe
```

## Averages and products

- `averages="Pclass"` shows what each group would average if the groups were alike in all other factors, and compares them.
- `products=[["Sex", "Pclass"]]` lets the effect of one factor depend on another.

```
ithax-ml test regression passengers Fare Sex Pclass --product Sex,Pclass --averages Sex
```

## Rows that belong together

For pupils in classes or patients in wards, name the group: `cluster="ward"`. With `alike=True` the rows of a group also resemble each other in the calculation (GEE), which needs at least 20 groups.

## Blanks

Rows with a blank are left out. `fill_blanks=True` fills the blanks in the factors 20 times from what the other columns say, and widens the ranges by how much the fills differ. Your table stays as it is.

## Labels with too few rows

A label with a single row is left out and named, and so is one whose rows all lie in one cluster. Join it with another label, or collect more rows.
