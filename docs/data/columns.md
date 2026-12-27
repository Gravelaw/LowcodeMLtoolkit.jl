# Codes, units, formulas and rules

Say what the values of a column mean, work out new ones, and have them checked.

## Names for codes

A table often holds 1, 2 and 3 where people say "Phase I", "Phase II" and "Phase III". Below a chart whose labels are only numbers, press "Name them" and write a name beside each code, or paste a list. Data has the same under the name of a column, and "Names from a file" names many columns at once: from a table with the columns `column`, `code` and `name`, or from a data dictionary of REDCap. What does not fit is listed before anything is saved. From then on charts, dashboards, the overview, tests and models say the name. No number changes, and filters, formulas and SQL still use the code: `phase == 3`. Say whether the codes are steps on a scale, labels without an order, or amounts that stay numbers. The names go along when tables are joined, copied or replaced by a newer file. If two tables under each other name a code differently, the new table gets no names for that column and says why.

```
ithax-ml names trial phase 1="Phase I" 2="Phase II" 3="Phase III" --title "Study phase"
ithax-ml names trial --from codes.csv
project.names("trial", phase={2: "Phase II", 3: "Phase III"})
```

## Several measures in one column

Laboratories often send one row per test: `value` is glucose in one row and sodium in the next. The overview notices this and asks, for example, "Is value something else for each test?". After Yes, every test has its own smallest, median and largest value, results that were entered twice with different numbers are listed by name, and the mixed column is compared with nothing. After No, the question does not come again. A model that uses the mixed column says so in its notes. The app looks for another test of the same person at the same visit or date. Without a visit or date it cannot tell a repeat from a second visit, so it lists none.

Results such as `<12` are below the limit of measurement. On Clean you can leave them as text, make them blank, or use the limit as the number. The last way makes two new columns: the number, and one that marks the rows at the limit.

```
ithax-ml measures lab value=test    # value=no for one measure
project.measures("lab", value="test")
```

A model keeps the names it was trained with. `/v1/schema` lists them, and `/v1/predict` adds a `label` beside the code only when a request asks for it with `"labels": true`, so programs that read the answers today go on as before.

## Choosing among many columns

Wherever you choose several columns, there is a search, numbered columns can be ticked as a whole, and what you chose stays in view above the list.

Where models learn, filling with an average, scaling (standardizing) and encoding are not steps, because they learn from many rows. They are under "4 Prepare for models" on the same page, and learn from the training rows only.

## Formulas

"Write a formula…" suggests columns and functions while you type. After a short pause it shows what the formula gives in the first rows, or says what is wrong. "Functions" lists all of them with an example from your table, such as `years_between(born, admitted)` for an age in full years, or `wave(month(day), 12)` so that December lies beside January. Under "Changes", "Change…" opens a saved formula again. On the command line, `ithax-ml formula people "years_between(born, admitted)"` tries one, and `ithax-ml formula people` lists the functions.

## Rules

"Keep or remove rows…" can also keep all rows and only warn. Choose "Only warn: set a rule" and say what must be true: conditions such as "discharged is at least admitted", limits, allowed labels, the form of a text, or values that are not repeated. The page shows how many rows break it, and which. Under "More" you can let a rule stop: then a check fails, and a model gives no answer for such a row. A blank breaks no rule. Broken rules appear under "Found", and "Changes" lists all of them.

```python
p.rules(
    "stays",
    [
        {"formula": "discharged >= admitted", "level": "stop"},
        {"column": "age", "min": 0, "max": 120, "when": 'kind == "person"', "share": 1},
    ],
)
p.check("stays")
```

On the command line, `ithax-ml rules stays rules.json` sets them, and `ithax-ml rules stays` checks them and ends with code 3 when a rule that stops is broken. A model takes along the rules that one new row can be checked with.

```
ithax-ml clean study --similar city
```

In Python, `p.similar_spellings("study", "city", alike="loose", times=5)`. Both only propose; the pairs go into a `replace` step.

## Numbers with units

"Clean this table" finds columns such as `52 kg` and says how many values have which unit. The fix makes a new column in the unit you choose. In the list of types on Data, "Numbers with units…" opens the same form. It knows units of weight, length, volume, time, temperature, pressure and energy. A number without a unit stays blank, unless you say what it is in: `in_unit(weight, "kg", "kg")`. Stone and gallons are not known, because "11 st 4" is two numbers and gallons differ by country.

## Values that a formula cannot read

In your own table, `in_unit`, `amount`, `read_date`, `with_time` and `from_unix` give a blank, and the finding says how many. In new rows to predict, such a value stops the scoring and names the row, because "52 stone" is not the same as "not known". A comparison with the training rows looks at the numbers that were read, not at the text.
