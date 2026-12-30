# Compare runs

The page **Model** lists runs that learned from the same rows, with the difference to the best one and its 95% range. **Compare in detail** shows two of them side by side.

```
ithax-ml compare 1 2 --detail
```

- **Could be chance**, or "within noise", means that the data can't tell the two apart. Prefer the simpler model.
- With several runs, some look better by luck. So a difference is only called clear when it holds for all of them together.
- **Too close to matter:** say how small a difference is still worth something, with **Smallest difference that matters** or `--matters 0.01`.
- **Always the average** is the guess without a model. A run has to beat it.
- Runs on different splits aren't ranked together.

## Where does it go wrong?

| Question | On the page Model | Command |
| --- | --- | --- |
| Which rows did it get most wrong? | Show the largest errors | `ithax-ml errors 1` |
| Is it equally good for everyone? | Is it equally good for everyone? | `ithax-ml slices 1 Sex` |
| Which groups could be predicted better? | Weak spots | `ithax-ml weak 1` |

A group with a large error isn't always a fault of the model, because some groups are harder to predict. A **weak spot** is a group where a correction, learned on one half of the rows, also helped on the other half. Finding none doesn't prove that there is none.

## Would more rows help?

Before you collect more rows, press **Find out** under **Would more rows help?**, or:

```
ithax-ml more-rows 1
```

The model learns again from an eighth, a quarter and half of its rows, and is scored on the same left-out rows each time. What the last doubling brought is about the most that the next one can bring. With a split by time the newest rows are kept, so you see whether the older ones help. It speaks of more rows of the same kind, not of rows from another place.

## Rules that answers must meet

A model can score well and still get answers wrong that anyone in your field knows. Write those down under **Rules that answers must meet** on the page of a run, or in a file:

```json
[{"when": "age < 18", "answer": "no", "share": 95}, {"min": 0}]
```

```
ithax-ml answer-rules --table loans --file rules.json
ithax-ml answer-rules 1
```

The first rule says that at least 95% of the rows where `age < 18` must get the answer `no`. The second is for a model that predicts a number: no answer may lie below 0. Leave out `when` for all rows, and `share` when every row must meet it.

Rules belong to the table, so every run is checked against them, on its left-out rows. They change no answer. A model that breaks one can go to production only with a reason, and `answer-rules 1` ends with code 3.

In Python: `p.side_by_side(a, b)`, `p.largest_errors(a)`, `p.slices(a, "Sex")`, `p.weak_spots(a)`, `p.more_rows(a)`, `p.answer_rules("loans", rules)`, `p.check_answers(a)`, and `p.out_of_fold(a)` for every validation prediction.
