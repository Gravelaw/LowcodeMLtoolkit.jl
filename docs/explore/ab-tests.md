# Shares and A/B tests

## Is a share different?

On **Explore**, this question asks what to compare the share with.

| Compare with | In Python | Method |
| --- | --- | --- |
| Nothing | `p.compare_shares("passengers", "Survived")` | Wilson's range |
| A share you expected | add `expected=0.4` | exact binomial test |
| The same people at another time | `p.compare_shares("visits", "pain_free", person="patient", moment="week")` | McNemar for two moments, Cochran's Q for three to ten |
| Other people | `p.relate("passengers", "Sex", "Survived")` | chi-squared, or Fisher with `exact=True` |

For the same people you need one row for each person and moment. Whoever missed a moment is left out and counted. If somebody answered twice, don't compare them as if they were different people: the p-value would be wrong.

```
ithax-ml test shares visits pain_free --person patient --moment week
ithax-ml test shares visits pain_free --expected 0.4
```

## Which of two versions is better?

You need one row for each visitor. The answer comes in this order:

1. **Did each version get its part of the visitors?** If not, something sorts them. Find out what before you look at the difference.
2. **Is the planned number reached?** Before that you see a range, but no p-value and no verdict. Looking until a difference shows finds one by chance.
3. **How large is the difference?** In points for a share, or in the unit of the number, with its range.

```python
p.compare_ab("visits", "version", "bought", control="old", planned=3841)
```

```
ithax-ml test ab visits version bought --control old --planned 3841
```

The planned number is per version. With `control_share=0.8` the old version should get 80% of the visitors. `chances=True` says how sure it is that one version is better, instead of a p-value.

## How many rows do I need?

Works for an average, a share, or the time until something happens. Give the smallest difference that matters to you, not the one you found. With the number you get, 80% of such studies find that difference.

```python
p.plan_rows("share", base=0.10, smallest=0.02)
```

```
ithax-ml test plan share --base 0.1 --smallest 0.02
```

- For an average you also need how much the number varies. The app fills it in if your table has the column.
- If the rows are fixed, ask **What can my rows show?** instead.
