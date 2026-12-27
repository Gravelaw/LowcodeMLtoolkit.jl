# Compare runs

Find out whether one model is really better, and where it goes wrong.

## Read a comparison

The interval is corrected for folds that share training rows. "Within noise" means the data cannot tell the two models apart. Runs on different splits are not ranked.

## Look closer

```python
p.side_by_side(a, b)  # what was set otherwise, and on how many rows both, one or none was right
p.slices(a, "Sex")  # scores per group, each with its 95% range
p.weak_spots(a)  # groups that could be predicted better
p.largest_errors(a)  # the rows it got most wrong, with what it read there
p.out_of_fold(a)  # a polars table with every validation prediction
a["explanation"]  # permutation importance, coefficients or gain
```

The same on the command line: `ithax-ml compare 1 2 --detail`, `ithax-ml slices 1 Sex`, `ithax-ml weak 1` and `ithax-ml errors 1`. In the workbench they are on the Model page, in "Compare in detail", "Is it equally good for everyone?" and "Show the largest errors".

## What a weak spot is

A group with a large error need not be a fault of the model, because some groups are harder to predict. So the validation rows are cut in two halves. The first picks the five groups that are worst beside a simple guess for the same group, and learns a correction for each. The second tells whether that correction lowers the error by more than chance. Groups that are only harder stand below, under that name. With 3,000 rows, a group in which the model is right the wrong way round was found nearly always and a small shift in half of the cases, so finding none does not mean that there is none.

## The simple guess

The simple guess that every run is compared with is the best single number for its score: the average for RMSE, the middle value for MAE. Runs from earlier versions were compared with the average, and still say so.
