# Clean a table

Every fix is a step that you can see, change and undo. The rows as imported never change.

## In the browser

On **Data**, press **Clean this table**. Tick columns on the right, choose a fix on the left, press **Show what changes**, then **Save this fix**. The list shows only fixes that suit the ticked columns.

**Clean before you [set test rows aside](../model/test-rows.md).** After a later fix, you have to set them aside again.

- **Found** lists what stands out: repeated rows, a total in the last row, blanks, codes such as 999, spellings of the same value, numbers kept as text.
- **Blanks** shows where values are missing.
- **Changes** lists every saved fix, with **Undo**.

## Rename columns

On **Clean this table**, open a column and press **Rename…**. **Rename a column…** in the list of fixes also has **Tidy all names at once**, which makes `Total due (%)` into `total_due_pct`. Types, rules, charts and models follow the new name. Saved queries and your own Python code don't; the page lists them before you save.

```
ithax-ml clean passengers --rename Fare=fare --dry-run
ithax-ml clean passengers --tidy-names
```

## Codes for "not known"

Choose **Turn wrong values into blanks…** and type the value, such as 99. The page shows where it stands far from all other values, and is probably a code. An age of 99 can be real.

## Similar spellings

Choose **Replace values…**, tick a column and press **Find similar spellings**. You see values that differ only in capitals, spaces or accents, and possible typing errors. Nothing is ticked for you: "hyperthyroidism" and "hypothyroidism" are only two letters apart.

## Fill blanks from other rows

`within` keeps patients, shops or players apart. `order` says which row comes first.

```python
p.steps(
    "visits", [{"op": "fill", "columns": ["weight"], "how": "forward", "within": ["patient"], "order": "day"}]
)
```

| `how` | Takes |
| --- | --- |
| `forward` | the last known value |
| `backward` | the next known value |
| `between` | a straight line between the two |
| `same` | the one known value of the group, for facts that never change |
| `mean`, `median`, `common` | a statistic; only in projects that train no model |

- `backward`, `between` and `same` can use later rows. If a model must answer on that day, use `forward`.
- Fill before you combine tables. In a table with one row per patient, the row before is somebody else.
- For values in another table, see [Match by time](match-by-time.md).
- A single new row has no neighbours, so when you predict, the [preparation](../model/prepare.md) fills its blanks.
- Averages of all rows would also know the test rows. That is why models fill them in the preparation instead.

## One number from many columns

**Calculate across several columns…** gives a total, average, smallest, largest or count for each row. In a formula: `total(pain_1, pain_2)`, `average(...)`, `min(...)`, `max(...)`, `filled(...)`. Blanks don't count. `min` and `max` need several values; for the smallest value of a whole person or shop, use [Combine tables](combine.md).

## Change against a base column

With one column per visit, tick them all and choose **Change against a base column…**. The first ticked column is the base, unless you choose another. Each other column gets a new one, such as `hb_v2_change`, as a difference or in percent. In percent, a base of 0 gives a blank, and the page counts these rows.

A chart shows the average change per column. Every new column is a fix of its own, and one press on **Undo** takes all of them back.

```python
p.change("study", "hb_v1", ["hb_v2", "hb_v3"], percent=True)
```

```
ithax-ml change study hb_v1 "hb_v*" --percent         # shows what it would give
ithax-ml change study hb_v1 "hb_v*" --percent --save  # keeps it
```

## Keep a cleaned copy

Fixes are saved in the project at once. For a table or file of its own, press **Save as a new table or file…**:

```python
p.save_copy("passengers", "passengers cleaned")
p.save_file("passengers", "cleaned.xlsx")  # or .csv, .parquet, .duckdb
```

```
ithax-ml save passengers --file cleaned.xlsx
```

To predict new files, train on the first table, not on the copy. Its models repeat the fixes on every new file.

## In Python

`suggest_cleaning` finds problems and brings a ready step for each. `preview_step` shows what a step would change. Neither saves anything.

```python
p.suggest_cleaning("passengers")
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
| `filter`, `derive` | Keeps rows, or makes a column, by a [formula](columns.md#formulas) |
| `replace` | Swaps values in a `column` or several `columns` |
| `tidy` | Removes extra spaces; `case` makes letters `lower`, `upper` or `title` |
| `fill` | Fills blanks with a `value`, or from other rows with `how` |
| `blank` | Turns `values`, or everything `below` or `above` a limit, into blanks |
| `drop_missing` | Removes rows with a blank in `columns` |
| `dedupe` | Removes repeated rows. Look first: two people can have the same answers |
| `rename` | `{"op": "rename", "names": {"Income": "income"}}` |
