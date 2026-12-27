# Blanks

See where values are missing and why, and choose how models fill them.

## Where are the blanks, and why?

Columns that are blank in the same rows are one line in "Where are the blanks?". Below the picture stands what goes with them: "income is blank for 31 of 100 rows with age over 60, for 6 of 100 under 30". Filling such blanks with the average makes the older people look like the others. Values that were taken only at some visits are named too, because they are blank by plan. In Python it is `p.blanks("customers")`, on the command line `ithax-ml blanks customers`.

## Blanks

The part "Blanks" of the same page draws which rows are blank in which columns, and sorts the columns into mostly, partly and hardly blank. Columns that are blank in the same rows are one line, and so are numbered columns such as `visit_1` to `visit_40`. "What to do…" offers, per line, to leave the blanks, to choose how models fill them, to add one yes/no column that marks them, not to use the columns, to remove the rows, or as a last resort to type a value. It says how many rows would go before you choose.

## Fill blanks by statistics

`p.suggest_fills("passengers")`, or `ithax-ml fills passengers`, says for each column how a model should fill it, and why. It hides one known value in five, guesses it with the average, the middle value and an estimate from the other columns, and compares the errors. The estimate is taken when it misses by at least 10% less than the average. Otherwise a long tail gets the middle value and an even spread the average. Columns with two values get the most common one, and labels keep "missing" as an answer of their own. A column that is mostly blank is not estimated. Ids and the target are never filled.

The table keeps its blanks. `p.prep("passengers", {"numeric_missing": "auto"})` applies the suggestions to new models: each run learns the values again from its own training rows. Tree models get the blanks as they are. In the browser: "Clean this table", "Fill blanks by statistics…", which also draws the values before and after. The `fill` step with a typed `value` is for blanks whose meaning you know.
