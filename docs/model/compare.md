# Compare runs

The page **Model** lists runs that learned from the same rows, with the difference to the best one and its 95% range. **Compare in detail** shows two of them side by side.

```
ithax-ml compare 1 2 --detail
```

- **Could be chance**, or "within noise", means that the data can't tell the two apart. Prefer the simpler model.
- **Always the average** is the guess without a model. A run has to beat it.
- Runs on different splits aren't ranked together.

## Where does it go wrong?

| Question | On the page Model | Command |
| --- | --- | --- |
| Which rows did it get most wrong? | Show the largest errors | `ithax-ml errors 1` |
| Is it equally good for everyone? | Is it equally good for everyone? | `ithax-ml slices 1 Sex` |
| Which groups could be predicted better? | Weak spots | `ithax-ml weak 1` |

A group with a large error isn't always a fault of the model, because some groups are harder to predict. A **weak spot** is a group where a correction, learned on one half of the rows, also helped on the other half. Finding none doesn't prove that there is none.

In Python: `p.side_by_side(a, b)`, `p.largest_errors(a)`, `p.slices(a, "Sex")`, `p.weak_spots(a)`, and `p.out_of_fold(a)` for every validation prediction.
