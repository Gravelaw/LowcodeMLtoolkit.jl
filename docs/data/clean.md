# Clean a table

Every fix is a step that you can see, change and undo. The rows as imported never change.

## In the browser

On **Data**, press **Clean this table**. Tick columns on the right, choose a fix on the left, press **Show what changes**, then **Save this fix**. The list shows only fixes that suit the ticked columns.

**Clean before you [set test rows aside](../model/test-rows.md).** After a later fix, you have to set them aside again.

- **Found** lists what stands out: repeated rows, a total in the last row, blanks, codes such as 999, spellings of the same value, broken letters, numbers kept as text.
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

## Replace a part of a text

In **Replace values…**, choose under **What to find**:

- **Letters in a value**: every sign means itself, so a dot is a dot.
- **A pattern**: a regular expression. `$1` in the new text is what the first pair of brackets found.

A text of which nothing is left becomes a blank. A column of numbers, dates or yes and no stays what it is. If a new value doesn't fit, such as `Phase I` among numbers, the app asks what the column should become. Before you save, the page names different values that become the same.

```python
p.steps(
    "trials",
    [{"op": "replace", "column": "phase", "match": "part", "values": {"phase ": ""}, "any_case": True}],
)
```

## Split a column, put columns together

**Split a column…** makes several columns of one text: at a mark, after so many letters, or by a pattern. The app finds the usual mark and proposes how many columns the rows need, up to 20. **Put columns together…** is the way back. **Take a part out of a text…** gives a number, or what stands between two marks, such as the town in `Smith (Oslo)`. All three write [formulas](columns.md#formulas), so next month's file gets the same columns.

```
ithax-ml split-column people name --into last,first --save
```

```python
steps = p.split_column("people", "name", ", ", into=["last", "first"])
```

## Broken letters

`SÃ£o` in place of `São` comes from a file that was saved in one encoding and read in another. **Repair broken letters…** puts such values right, also when it happened twice. Only what can be put right without a loss changes.

## Fix only some rows

Click on a bar in the picture of a column and press **Choose these rows**. Another column narrows the choice. Then keep or remove these rows, or save a fix for them only. The condition is saved, never a list of rows, so the next file gets it too. In Python: `"only_where": "town == \"Oslo\""`.

## Correct one value

**Correct one value…** changes one cell. Say which column names the row, which row, the right value and why.

The value changes only while exactly one row has this name and still holds the old value. Otherwise nothing happens, and **Changes** says so. New rows with the same name are corrected too. If you correct what a model learns to predict, each run says so.

## Order or leave out columns

**Order or leave out columns…** moves columns by dragging, or with Alt and the arrow keys. A column that is left out is gone from charts, SQL and saved files. Nothing is deleted: undo the fix and it is back. Models give the same answers after a new order.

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
| `replace` | Swaps values in a `column` or several `columns`; with `match`, a `part` or a `pattern` |
| `tidy` | Removes extra spaces; `case` makes letters `lower`, `upper` or `title`; `accents` takes accents off |
| `letters` | Repairs broken letters |
| `fill` | Fills blanks with a `value`, or from other rows with `how` |
| `blank` | Turns `values`, or everything `below` or `above` a limit, into blanks |
| `drop_missing` | Removes rows with a blank in `columns` |
| `dedupe` | Removes [repeated rows](repeated-rows.md). Look first: two people can have the same answers |
| `columns` | `{"op": "columns", "order": ["id", "age"], "leave_out": ["note"]}` |
| `cell` | `{"op": "cell", "id": "code", "is": "K010", "column": "weight", "old": 16, "new": 61, "reason": "typing error"}` |
| `rename` | `{"op": "rename", "names": {"Income": "income"}}` |

`replace`, `tidy`, `letters`, `fill` and `blank` take `only_where`, a condition for the rows they change.
