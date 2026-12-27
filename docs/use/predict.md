# Predict new rows

Score a file, and trace later where its answers came from.

## Score in batch

```
ithax-ml score --model survival@production --in new.csv --out scored.csv --run-key 2026-12-24
```

A file with title rows needs the same options as the import: `--header-row`, `--sheet`, `--separator`, `--encoding` or `--sql`. The output appears complete or not at all. `--with-ids` puts columns that name the rows, such as `customer_id`, in front; the workbench always does. A note says when the model has learned from these very rows, and when a column is blank that never was in training: the answer there is a guess. Repeating the same `--run-key` does no work twice. One value that does not fit its type refuses the file. With `--rejects rejected.csv` such rows go there with their number and the reason, and the others are scored. `--reasons 3` adds the three columns that pushed each prediction most, such as `calls = 5 (+0.42)`, or for unusual rows the columns that stand out, such as `calls = 90 (usual: 2)`. A `.manifest.json` file next to the output records the model and the checksums.

## Predict from the original tables

A model that learned from tables that were put together can do that part itself. On Deploy, choose "I have the original tables" under "Rows", and one table for each. Every row of the first table gets an answer. A table that rarely changes can stay the one in the project. Each table gets the types and fixes it had, except that no row of the first one is removed.

```python
p.predict(run, {"patients": "patients_may.csv", "visits": "visits_may.csv"}, "may.csv")
```

```sh
ithax-ml score --model ill@production --table patients=patients_may.csv --table visits=visits_may.csv --out may.csv
ithax-ml score --model ill@production --inbox arrivals --out results
```

With `--inbox` it waits for subfolders of `arrivals` that hold a file for each table, such as `may/patients.csv` and `may/visits.csv`, and scores each once. The files must have stayed the same for 10 seconds, so that none is read while it is being copied (`--settle` changes that). If a file changes, that folder is scored again. `--once` stops when nothing is left. `ithax-ml drift` takes `--table` too.

This is refused when a row of the first table depends on other rows of it, such as a rank, "earlier orders of this customer" or a blank filled from the row before, because a new file may not hold those rows. The app reads your SQL for this and lets through what it knows to be safe: formulas over one row, joins, and sums, counts, averages, the smallest and largest per id. `first`, `last` and `mode` need an ORDER BY inside them, and rows of another table at the same place in an order, such as two visits on one day, are refused when they differ in a column that the query reads. Add another column to the ORDER BY, such as the time or the number of the visit. The app also puts some rows together twice, as a whole and in two halves. The run says why. In such a case, add the new files to the project together with the earlier rows, and predict from the finished table. It is also refused when one of the tables was itself made from others, or changed after they were put together. Predictions stand in the order of the first file. Columns that nothing uses may be missing from new files. A packed model carries the query and the names, types and fixes of the columns, never rows. An export gets `sources.sql` and `predict.py`, which need DuckDB but not Ithax-ML.

## A column with another name

When the new rows have `Income` and the model needs `income`, Deploy shows the column that may be the same one, and says whether its values look like those in training. "Yes, use it as income" is one press, and "Change" takes it back. Nothing is matched without your answer, and a column with values that cannot fit is refused. The answer is kept with the version of the model, for files with the same columns. Elsewhere, name it: `ithax-ml score ... --rename Income=income`, the same with `drift`, or `p.predict(run, "new.csv", "out.csv", rename={"Income": "income"})`. Over HTTP and in streams, send the names that the model learned.

## One bad row

Without more, one row that cannot be scored refuses the request, and the errors name each row and column. Send `"on_error": "skip"` with the rows, and the good ones get their answers: `rows` says which row each prediction belongs to, and `errors` what was wrong with the others. With `"strict": true`, rows with unknown columns, labels the model never met or numbers far outside the training rows count as bad too.

## Rows unlike the training rows

The model still answers, and a note tells you how many there are, in every way of scoring:

- A label the model never saw, or a blank where training had none, counts as the average row. Tree models give what their trees say.
- A number far outside the training rows is named: "income: 1 value is far outside the training rows (7000, they reached 160)". Far means more than half the width of the training values beyond them. A tree answers as for its highest value; a network or a line goes on, so its answer can run away. Versions registered before the app kept these limits say that it is not known.
- A predicted number too large to write stays blank. This happens with a logarithm of the target and inputs far from the training rows. An answer more than 10 times the largest value in training is kept, but look at its inputs first.

## Trace a prediction file

`ithax-ml lineage scored.csv` goes back to the model, the approval, the split and the training file. The same with `p.lineage("scored.csv")`, or on the Deploy page under "Where does a prediction file come from?".

| Exit code | Meaning |
| --- | --- |
| 0 | done |
| 1 | unexpected problem |
| 2 | wrong usage |
| 3 | the data does not fit |
| 4 | a gate failed |
| 5 | drift alert |
| 6 | a model file was damaged or changed, or needs `--allow-code` |
| 7 | out of memory, or stopped before the memory was full |
| 8 | project busy or changed, try again |

## Too large for the memory

Work on the command line stops at the same limit as a job in the app: three quarters of the computer's memory, with all its processes together. It says so, ends with code 7 and never leaves half a run or table. Trials that a tuning finished are kept, and the message shows the best one. Use fewer columns or rows. There is no such limit in Python, where the work is part of your own program, nor for `ui`, `mcp`, `serve` and `stream`, which keep running; jobs started from `ui` and `mcp` have it.
