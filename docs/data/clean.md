# Clean a table

Every fix is saved as a step that you can see, change and undo. The rows as imported never change.

## Find what needs cleaning

`p.suggest_cleaning("passengers")`, or `ithax-ml clean passengers`, looks for repeated rows, a total in the last row, blanks, stand-ins for "unknown" such as 999, different spellings of the same value and numbers kept as text. Codes such as -9 are found in numbered columns with answers on a short scale, and are one finding for all of them. Each finding brings a ready step, except a question such as "Is Male the same as M?". `limits` in the answer says what the search can miss. `p.preview_step("passengers", step)` shows what a step would change. Nothing is saved by either.

## Without a formula

In the browser, open the Data page and press "Clean this table". On the right you see every column with its quality: a small picture of its values, its range, the share of blanks, how many different values it has, and what was found in it. Tick the columns to fix there. On the left you choose the fix: fill or remove blanks, keep or remove rows, replace values, calculate with two columns or across many, take a part of a date, put numbers into groups. You see the rows and values that change before you save, and you can undo each fix. The file itself never changes.

"Found" lists what stands out in the whole table, "Blanks" shows where values are missing, and "Changes" has everything that was saved.

## Clean up with table steps

Steps run before anything else and are saved in the project.

```python
p.steps(
    "passengers",
    [
        {"op": "filter", "formula": "Fare > 0"},
        {"op": "derive", "name": "family", "formula": "SibSp + Parch + 1"},
        {"op": "replace", "column": "Embarked", "values": {"S": "Southampton", "C": "Cherbourg"}},
        {"op": "dedupe", "columns": ["PassengerId"]},
    ],
)
```

| Step | What it does |
| --- | --- |
| `filter`, `derive` | keeps rows, or makes a column, by a formula. A result such as 1 / 0 is a blank. |
| `replace`, `tidy` | swaps values in a `column` or in several `columns`; removes extra spaces and, with `case`, makes letters `lower`, `upper` or `title` |
| `fill` | puts a fixed `value` where `columns` are blank, or with `how` a value from other rows, see below |
| `blank` | turns `values`, or everything `below` or `above` a limit, into blanks |
| `drop_missing`, `dedupe` | removes rows with a blank in `columns`; removes repeated rows |
| `rename` | gives columns new names: `{"op": "rename", "names": {"Income": "income"}}` |

Write a column name with spaces as `[Total due]`.

## Rename columns

On "Clean this table", open a column and press "Rename…". Before you save, the page says what follows by itself, such as the use of the column, its type, its rules, later fixes, saved charts and dashboards, and what you have to change: saved queries and your own Python code keep the old name. "Tidy all names at once" makes `Total due (%)` into `total_due_pct`, for all columns. No value changes, and undoing the fix brings the old names back. The next file may have the old names or the new ones. A model keeps the names it learned, and still reads the table. On the command line:

```
ithax-ml clean passengers --rename Fare=fare --dry-run
ithax-ml clean passengers --tidy-names
```

In Python: `p.rename("passengers", {"Fare": "fare"})`. With `save=False` it only says what the new name would touch.

## A code for "not known", such as 99

Choose "Turn wrong values into blanks…" and type the value. The page says which columns hold it, and where it stands far from all other values. There it is probably a code. Where it lies among the others, such as an age of 99, it can be real. In Python: `p.find_values("passengers", [99])`.

## Different spellings and typing errors

On "Clean this table", choose "Replace values…", tick a column and press "Find similar spellings". First come values that differ only in capitals, spaces, accents, punctuation or the order of words, such as `São Paulo` and `Sao Paulo`. Then come values that may be typing errors: one change from 5 letters on, two from 9. Swapped letters count as one change, and the common spelling needs ten times as many rows. Tick the groups that are the same, and change the name that stays if you like. None is ticked for you, because "hyperthyroidism" and "hypothyroidism" are also two changes apart. Values with different numbers, such as `visit 1` and `visit 2`, are never proposed.

## A report with a title and a total

When the column names seem to stand further down, "Add data…" shows the first rows and asks, before anything is imported. Elsewhere the first note names the row, and `ask_header=True` stops instead. A last row that says "Total" or "Sum", with a number that is the sum of the rows above, is found on "Clean this table". The fix removes every row with that word, so the total of the next file goes too. When rows are scored, no row is removed, so a total there still gets a prediction.

## Fill blanks from other rows

`fill` with `how` takes the last known value (`forward`), the next one (`backward`), or a straight line between the two (`between`). `within` keeps the rows of different patients, shops or players apart, and `order` says which row comes first:

```python
p.steps(
    "visits", [{"op": "fill", "columns": ["weight"], "how": "forward", "within": ["patient"], "order": "day"}]
)
```

- Several columns can be filled in one step. `within` and `order` take several as well: `"within": ["site", "patient"]` when patients are numbered from 1 in every site, and `"order": ["year", "visit"]` when the visits start again each year. The lowest number or the earliest date comes first, the next column decides between rows that are the same in the one before, and rows that are the same in all keep the order of the table. With several columns in `order`, `between` counts every row as one step.
- `same` is for facts that never change, such as a patient's sex or the material of a product: `{"op": "fill", "columns": ["sex"], "how": "same", "within": ["patient"]}`. It takes the one known value from any row of the same patient. Where these rows disagree the blank stays, and the page says how many there are.
- Do this in the table that has a row per visit, before you combine it with others. In a table with one row per patient, the row before is somebody else.
- If the value is in another table, such as laboratory results for a log, see [Match by time](match-by-time.md).
- A row without a patient or a day has no place among the others, so its blank stays. So does a blank before the first known value.
- A model repeats the fill when it predicts, from the rows that come with it. A single new row has no neighbours, so the preparation fills its blank.
- A forecast only offers `forward`, because it cannot know later rows.
- `mean`, `median` and `common` (the most common value) put a statistic into the table, for all rows or `within` each group. Only a project that explores and trains no models has them. Everywhere else they belong to the preparation, because an average of all rows also knows the test rows.
- When such a project goes on to predict, its filled tables stay as they are. Setting test rows aside undoes these fills in the table that you predict from, and the preparation fills the same columns with the same kind of value from training rows: `p.split("visits", move_fills=True)`, or `--move-fills` on the command line. In a table that was saved or combined after the fill it cannot be undone. The app then says so and leads to the table before it.

## One number from many columns

"Calculate across several columns…" gives the total, the average, the smallest, the largest or how many are filled in, for each row. In a formula: `total(pain_1, pain_2, pain_3)`, `average(...)`, `min(...)`, `max(...)` and `filled(...)`. Blanks do not count. A row with blanks only gets a blank, not 0.

## Where it is saved

A fix is saved in the table at once, as a line in `project.toml`. The rows as imported stay in the `data` folder of the project. The step Clean, above the table, shows it before and after, "See it as imported" shows the first rows, and "Where?" names the folders. To keep a cleaned version apart, press "Save as a new table or file…":

```python
p.save_copy("passengers", "passengers cleaned")  # restore=True also undoes the steps on the first table
p.save_file("passengers", "cleaned.xlsx")  # into the exports folder; .csv, .parquet and .duckdb work too
```

On the command line: `ithax-ml save passengers --as "passengers cleaned"` or `--file cleaned.xlsx`. To predict new files, train on the first table: its models repeat the steps on every new file, and models of a copy do not.

## Excel files

They hold the values as they are: text stays text, also `007` and `=1+1`, dates are dates, and blanks stay blank. The last sheet, "About", says which file and fixes the table comes from. Excel holds 1,048,575 rows and 15 digits per number: a longer table is refused, and columns with longer numbers are written as text, with a note. The numbers behind a chart, a test between groups and the list of runs can be saved as Excel files too.
