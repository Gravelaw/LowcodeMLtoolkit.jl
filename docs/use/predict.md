# Predict new rows

1. Add the file with the new rows on **Data**. It needs the columns that the model learned from.
2. On **Deploy**, choose the model, and the table under **Rows**.
3. Under **Write**, choose the answer, the chance or both.
4. Press **Predict**.

For a single row, choose **Type a row by hand** in step 2. Change a value, and the chance changes with it.

![Deploy with a row typed by hand: with 5 support calls the chance of yes was 13.8% and is now 48.6%, with the columns that pushed it.](../images/predict-light.png)

On the command line:

```
ithax-ml score --model titanic@production --in new.csv --out scored.csv
```

`--run 3` in place of `--model` uses a run that isn't [registered](versions.md).

| Option | What it does |
| --- | --- |
| `--with-ids` | puts columns that name the rows in front |
| `--reasons 3` | adds the three columns that pushed each prediction most |
| `--output both` | writes the answer and its chance; `range` writes the range of a number, or the likely classes |
| `--rejects bad.csv` | sets rows that can't be read aside; otherwise one bad value refuses the file |
| `--rename Income=income` | reads a column that has another name in the new file |
| `--run-key 2026-12-24` | makes sure that a repeated job doesn't run twice |

A CSV file holds each text as it is. If a text begins with `=`, `+`, `-` or `@`, Excel may take it for a formula. For data from other people, add the file to the project and save the table as an Excel file, where every text stays a text.

## Fixes of the new table

A table of the project is predicted with its own cleaning steps, and the answer says so. A file is read as it is.

- A step that the model repeats itself is done only once.
- Rows that a filter leaves out get no answer, unless the training table had the same filter.
- If two steps would disturb each other, nothing is predicted, and the message names them.

## Rows unlike the training rows

The model still answers, and a note counts them: labels it never saw, blanks where there were none, and numbers far outside the training rows. Trees then answer as for their highest value. A line or a network goes on, and can run far away.

## From the original tables

If the model learned from [combined tables](../data/combine.md), give it the original ones. On **Deploy**, choose **I have the original tables**, or:

```
ithax-ml score --model ill@production --table patients=patients_may.csv --table visits=visits_may.csv --out may.csv
```

A table with earlier rows, such as visits before each new row, has to reach up to the newest new row. Otherwise its figures can be too low, and the answer says so.

This is refused if a row depends on others of the first table, such as a rank or a fill from the row before, and the message says why. Then combine the new files in the project the same way, and predict from the result.

To handle folders as they arrive, use `--inbox arrivals --out results`. Each subfolder needs a file per table.

## Trace a prediction file

```
ithax-ml lineage scored.csv
```

goes back to the model, who approved it, its test rows and the training file.

For scripts, see the [exit codes](../start/command-line.md#in-a-script).
