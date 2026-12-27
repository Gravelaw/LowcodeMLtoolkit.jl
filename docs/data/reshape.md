# Turn columns into rows, and back

A file with `visit_1` to `visit_40` cannot be charted or tested by visit. On "Combine tables", choose "Turn columns into rows, or back". One table is enough.

1. Choose the table. Columns that differ only in a number are found and listed together.
2. Tick those that belong in rows and name the number, such as `visit`. The page shows the size and five rows before and after.
3. Save. The new table remembers how it was made, so "Update this table" makes it again when the first one changes.

Blanks stay as rows, unless you tick "Leave out rows where all of them are blank". The column that names the person gets the use Group, so a split never divides a person. A table without such a column gets `source_row`. Rows set aside as test rows in the first table do not come along.

"Make one column per value" is the way back: choose the column that gives the names, what fills the new columns and what one row is about. When several values fall into one place, choose the first, average, total, lowest or highest. Columns that change within one new row are left out, and the page names them. 200 new columns are allowed, up to 1,000 if you say so. Above 50 million rows the app refuses.

```python
p.reshape("study")  # lists the numbered columns
p.reshape("study", save="visits", families=["weight", "pain"], counter="visit")
p.reshape(
    "visits", save="study_again", way="columns", row=["patient_id"], names="visit", values=["weight", "pain"]
)
```

```
ithax-ml reshape study weight pain --counter visit --save visits
ithax-ml reshape visits --names visit --values weight,pain --row patient_id --save study_again
```

Columns with other names: `families={"weight": ["first_kg", "last_kg"]}`, or `weight=first_kg,last_kg` on the command line. They are counted in that order.
