# Clean a table

Every fix is a step that you can see, change and undo. The rows as imported never change.

**Clean before you [set test rows aside](../model/test-rows.md).** After a later fix, you have to set them aside again.

## In the browser

1. On **Data**, open the table and press **Clean this table**.
2. On the right, tick the columns to fix.
3. On the left, choose a fix. The list shows only those that suit the ticked columns.
4. Press **Show what changes**.
5. Press **Save this fix**.

![Replace values in the column city: the page shows the values before and after, and that 832 values would change.](../images/clean-light.png)

Not sure what is wrong? The tabs above the columns help:

- **Found** lists what stands out: repeated rows, a total in the last row, codes such as 999, spellings of the same value, broken letters, numbers kept as text.
- **Blanks** shows where values are missing. [More on blanks](blanks.md)
- **Changes** lists every saved fix, with **Undo**.

## Which fix?

| You want to | Choose |
| --- | --- |
| Turn a code for "not known", such as 99, into a blank | **Turn wrong values into blanks…**. The page shows values far from all others. An age of 99 can be real |
| Join spellings of the same value | **Replace values…**, **Find similar spellings**. Nothing is ticked for you: "hyperthyroidism" and "hypothyroidism" are only two letters apart |
| Change a part of a text | **Replace values…**, then **Letters in a value** or **A pattern** under **What to find** |
| Make several columns of one text | **Split a column…**: at a mark, after so many letters, or by a pattern |
| Make one text of several columns | **Put columns together…** |
| Take out a number, or the town in `Smith (Oslo)` | **Take a part out of a text…** |
| Read `São` instead of `SÃ£o` | **Repair broken letters…**. Only what can be put right without a loss changes |
| Get a total or average of several columns in each row | **Calculate across several columns…**. Blanks don't count |
| See the change since the first visit | **Change against a base column…** |
| Remove rows that are there twice | **Remove repeated rows…**. See [repeated rows](repeated-rows.md) |
| Change one cell | **Correct one value…** |
| Move columns, or hide some | **Order or leave out columns…** |
| Do anything else | **Write a formula…**. See [formulas](columns.md#formulas) |

## Rename columns

Open a column on **Clean this table** and press **Rename…**. **Rename a column…** also has **Tidy all names at once**, which makes `Total due (%)` into `total_due_pct`.

Types, rules, charts and models follow the new name. Saved queries and your own Python code don't.

```
ithax-ml clean passengers --rename Fare=fare --dry-run
ithax-ml clean passengers --tidy-names
```

## Replace a part of a text

With **Letters in a value**, every sign means itself, so a dot is a dot. **A pattern** is a regular expression, and `$1` in the new text is what the first pair of brackets found.

```python
p.steps(
    "trials",
    [{"op": "replace", "column": "phase", "match": "part", "values": {"phase ": ""}, "any_case": True}],
)
```

## Split a column

The app finds the usual mark and proposes how many columns the rows need, up to 20.

```
ithax-ml split-column people name --into last,first --save
```

```python
steps = p.split_column("people", "name", ", ", into=["last", "first"])
```

## Fix only some rows

1. Open a column and click a bar in its picture.
2. Press **Choose these rows**. Another column narrows the choice.
3. Keep them, remove them, or save a fix for them only.

The condition is saved, not a list of rows, so the next file gets it too. In Python: `"only_where": "town == \"Oslo\""`.

## Correct one value

Choose **Correct one value…**. Say which column names the row, which row, the right value and why. The value changes only while exactly one row has this name and still holds the old value. Otherwise nothing happens, and **Changes** says so.

## Fill blanks from other rows

In the browser, choose **Fill from the row before or after…**. In Python, `within` keeps patients, shops or players apart, and `order` says which row comes first.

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

- **If a model must answer on that day, use `forward`.** The others can use later rows.
- Fill before you combine tables. In a table with one row per patient, the row before is somebody else.
- For values in another table, see [Match by time](match-by-time.md).
- To fill with an average for a model, use its [preparation](../model/prepare.md). It never looks at the test rows.

## Change against a base column

Tick all visits. The first ticked column is the base, unless you choose another. Each other column gets a new one, such as `hb_v2_change`, as a difference or in percent.

```
ithax-ml change study hb_v1 "hb_v*" --percent         # shows what it would give
ithax-ml change study hb_v1 "hb_v*" --percent --save  # keeps it
```

```python
p.change("study", "hb_v1", ["hb_v2", "hb_v3"], percent=True)
```

## Keep a cleaned copy

Fixes are saved in the project at once. For a table or file of its own, press **Save as a new table or file…**:

```
ithax-ml save passengers --file cleaned.xlsx
```

```python
p.save_copy("passengers", "passengers cleaned")
p.save_file("passengers", "cleaned.xlsx")  # or .csv, .parquet, .duckdb
```

**To predict new files, train on the first table, not on the copy.** Its models repeat the fixes on every new file.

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
