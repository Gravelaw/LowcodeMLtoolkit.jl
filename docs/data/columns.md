# Codes, units, formulas and rules

Say what the values of a column mean, work out new ones, and have them checked.

## Names for codes

A table often holds 1, 2 and 3 for "Phase I", "Phase II" and "Phase III". On **Data**, open the names below the column and write one beside each code. Charts, tests and models then show the names.

Values don't change: filters, formulas and SQL still use the code, such as `phase == 3`. **Names from a file** names many columns at once, from a table with `column`, `code` and `name`, or a REDCap data dictionary.

```
ithax-ml names trial phase 1="Phase I" 2="Phase II" 3="Phase III"
ithax-ml names trial --from codes.csv
```

## What the values mean

On **Data**, open a column and press **What … means**. Say whether its values are steps in an order, labels, yes or no, amounts or counts, and move the steps into place. The app suggests an answer, but nothing follows it until you save.

- Charts and tables keep your order, not that of the alphabet.
- **Compare groups** compares steps by their ranks and amounts by their averages.
- New trainings read the column that way, with every kind of model. Models trained before stay as they are.
- A code with only a name is still read as a number, and the run says so.
- **Counts as** makes a value a blank with a reason: not known, refused, or does not apply.

```
ithax-ml names visits level --kind steps --order low medium high
ithax-ml train lightgbm --meaning level=place      # for this run, 1, 2, 3
```

```python
p.names("visits", level={"kind": "steps", "order": ["low", "medium", "high"]})
p.train("lightgbm", meanings={"level": "labels"})
```

Older versions of the app refuse a model that follows a meaning, because they would answer wrongly.

## Categories that no row has

A data dictionary may list seven severities while your table has only four of them. Keep all seven, so that names never slip to the wrong code and a model knows what to do when the others turn up.

Under **What … means**, choose **Add a category**, **Names from a file** or **Paste a list**. Where the file and the table have different names for a code, both stand side by side and you choose. Then say what a model does **when it meets** such a category:

| Rule | What the model answers | Standard for |
| --- | --- | --- |
| `between` | a mix of its two neighbours with rows, by its place in the list; beyond the ends, like the nearest one | steps in an order |
| `average` | like an average row | labels |
| `same:3` | the same as for 3, with your reason and name | |
| `refuse` | nothing: the row is refused | |

```
ithax-ml names visits severity 0=None 2=Mild 5=Severe --without-rows 2 5 0=same:1 --why "Treated alike" --by "Dr Lee"
ithax-ml names visits severity --complete
ithax-ml try-step 3 severity
```

- A model never learned anything about these categories. The run, the model card and the report name them and the rule.
- The rule holds for new trainings of every kind, for live models and exports. Forecasts don't use it.
- **Try it on a known step**, on a run, leaves out a step that has rows and compares the rule with the average.
- **This list is complete** turns every other value into a mistake that **Clean this table** shows. Without it, such a value is only pointed out.
- Charts and tables leave empty categories out, unless you tick **Show categories without rows**. Tests always leave them out and say so.
- **Watch** counts how often a live model met them, and says when there are enough known outcomes to train again.

## Several measures in one column

Laboratories often send one row per test: `value` is glucose in one row and sodium in the next. Say so, and each test gets its own numbers instead of one meaningless average.

```
ithax-ml measures lab value=test
```

Results such as `<12` are below the limit of measurement. On **Clean this table** you can keep them as text, make them blank, or use the limit as the number and mark the row.

## Formulas

**Write a formula…** suggests columns and functions while you type, and shows the result for the first rows. **Functions** lists all of them with an example from your table.

| Formula | Gives |
| --- | --- |
| `SibSp + Parch + 1` | a sum |
| `years_between(born, admitted)` | the age in full years |
| `wave(month(day), 12)` | the time of year, with December next to January |
| `distance_km(lat1, lon1, lat2, lon2)` | the kilometres between two places, in a straight line |
| `[Total due] / 100` | a column whose name has spaces |
| `part(name, ", ", 1)`, `rest(name, ", ", 2)` | the first part of a text; the second and all after it |
| `part_by(name, "[,;] *", 1)`, `cut(code, 1, 3)` | the first part by a pattern; the first three letters |
| `inside(name, "(", ")")`, `number_in(dose, 1)` | what stands between two marks; the first number |
| `join(" ", first, last)` | one text, without the blank parts |
| `join_all(",", a, b)` | the same; a blank between two values keeps its place |
| `entry(tags, 1)` | the first entry of a list such as `["a", "b"]` |

```
ithax-ml formula people "years_between(born, admitted)"
ithax-ml formula people                                  # lists the functions
```

A latitude beyond 90 or a longitude beyond 180 is no place, so the distance is blank there, and the page counts these rows. If most latitudes can only be longitudes, it asks whether the two are swapped.

## Numbers with units

For a column such as `52 kg` and `10 lb`, choose **Numbers with units…** and the unit you want. In a formula: `in_unit(weight, "kg")`. A number without a unit becomes blank, unless you name one: `in_unit(weight, "kg", "kg")`.

Values that can't be read become blanks in your table, and the app counts them. When you predict new rows, such a value stops the scoring and names the row.

## Rules

A rule says what must be true, such as an age between 0 and 120. Choose **Keep or remove rows…**, then **Only warn: set a rule**. The page shows which rows break it. A rule set to stop makes a check fail, and a model gives no answer for such a row.

```python
p.rules(
    "stays",
    [
        {"formula": "discharged >= admitted", "level": "stop"},
        {"column": "age", "min": 0, "max": 120},
    ],
)
p.check("stays")
```

`ithax-ml rules stays` checks them, and ends with code 3 if a rule that stops is broken. A blank breaks no rule.
